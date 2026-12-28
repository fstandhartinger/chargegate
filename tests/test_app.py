"""Unit & integration tests for ChargeGate."""

from __future__ import annotations

import base64
import io
import os
import tempfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from chargegate.app import create_app
from chargegate.dm_client import build_reax_payload, validate_pod_image_data_url
from chargegate.engine import (
    SAMPLE_CASES,
    DisputeInput,
    compute_final_decision,
    evaluate_deterministic_rules,
)


@pytest.fixture()
def client(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setenv("DATA_DIR", tmp)
        monkeypatch.setenv("DM_API_KEY", "")
        monkeypatch.setenv("STRIPE_SECRET_KEY", "")
        monkeypatch.setenv("FREE_DAILY_LIMIT", "3")
        monkeypatch.setenv("SESSION_SECRET", "test-salt-12345")
        app = create_app()
        with TestClient(app) as tc:
            yield tc


def test_ssr_and_seo_routes(client: TestClient):
    routes = [
        "/",
        "/chargeflow-alternative",
        "/stripe-smart-disputes-alternative",
        "/stripe-dispute-evidence-checklist",
        "/chargeback-win-probability-calculator",
        "/pricing",
        "/integrations",
        "/impressum",
        "/privacy",
        "/terms",
        "/dpa",
        "/checkout/cancel",
    ]
    for path in routes:
        res = client.get(path, headers={"X-ChargeGate-Test": "1"})
        assert res.status_code == 200, f"Route {path} returned {res.status_code}"
        html = res.text
        assert "<title>" in html
        assert 'meta name="description"' in html
        assert 'rel="canonical"' in html
        assert "DE296812612" in html
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("x-frame-options") == "DENY"

    sm = client.get("/sitemap.xml")
    assert sm.status_code == 200
    assert "/chargeflow-alternative" in sm.text
    assert "/stripe-smart-disputes-alternative" in sm.text
    assert "/stripe-dispute-evidence-checklist" in sm.text
    assert "/chargeback-win-probability-calculator" in sm.text

    rb = client.get("/robots.txt")
    assert rb.status_code == 200
    assert "Sitemap:" in rb.text

    hz = client.get("/healthz")
    assert hz.status_code == 200
    assert hz.json()["status"] == "ok"


def test_visa_ce3_and_ev_decisions():
    ce3 = SAMPLE_CASES["fraudulent_ce3"]
    inp = DisputeInput(
        platform=ce3["platform"],
        reason_code=ce3["reason_code"],
        currency=ce3["currency"],
        amount=ce3["amount"],
        dispute_fee=ce3["dispute_fee"],
        counter_fee=ce3["counter_fee"],
        ops_cost=ce3["ops_cost"],
        days_to_deadline=ce3["days_to_deadline"],
        avs_match=ce3["avs_match"],
        cvv_match=ce3["cvv_match"],
        three_ds_authenticated=ce3["three_ds_authenticated"],
        tracking_delivered=ce3["tracking_delivered"],
        address_match=ce3["address_match"],
        policy_disclosed=ce3["policy_disclosed"],
        ce3_prior_tx_count=ce3["ce3_prior_tx_count"],
        ce3_matching_elements=ce3["ce3_matching_elements"],
        support_chat=ce3["support_chat"],
        usage_and_tracking=ce3["usage_and_tracking"],
    )
    rules = evaluate_deterministic_rules(inp)
    assert rules.ce3_qualified is True
    assert rules.completeness_pct >= 75

    fake_reax = {
        "status": "ok",
        "model": "reax-1.5",
        "tier": "eu",
        "tee": True,
        "latency_ms": 140,
        "request_id": "dec_test1",
        "answers": {
            "evidence_strength": {"type": "noul", "noul": 0.88},
            "critical_gap": {"type": "choice", "choice": "none_ready_to_submit", "confidence": 0.85},
            "dispute_outcome": {"type": "score", "score": 3.7, "confidence": 0.8},
        },
    }
    dec = compute_final_decision(inp, rules, fake_reax)
    assert dec["verdict"] == "submit"
    assert dec["p_win"] >= 0.78
    assert dec["ev_net"] > 150
    assert "Visa Compelling Evidence 3.0" in dec["dossier_markdown"]


def test_weak_subscription_contradiction_accept():
    sub = SAMPLE_CASES["sub_weak_accept"]
    inp = DisputeInput(
        platform=sub["platform"],
        reason_code=sub["reason_code"],
        currency=sub["currency"],
        amount=sub["amount"],
        dispute_fee=sub["dispute_fee"],
        counter_fee=sub["counter_fee"],
        ops_cost=sub["ops_cost"],
        days_to_deadline=sub["days_to_deadline"],
        policy_disclosed=False,
        support_chat=sub["support_chat"],
        usage_and_tracking=sub["usage_and_tracking"],
    )
    rules = evaluate_deterministic_rules(inp)
    fake_reax = {
        "status": "ok",
        "model": "reax-1.5",
        "tier": "eu",
        "tee": True,
        "answers": {
            "evidence_strength": {"type": "noul", "noul": 0.10},
            "critical_gap": {"type": "choice", "choice": "contradiction_in_support_chat", "confidence": 0.92},
            "dispute_outcome": {"type": "score", "score": 0.4, "confidence": 0.9},
        },
    }
    dec = compute_final_decision(inp, rules, fake_reax)
    assert dec["verdict"] == "accept"
    assert dec["ev_net"] < 0


def test_expired_deadline_forces_accept():
    inp = DisputeInput(
        platform="stripe",
        reason_code="product_not_received",
        currency="EUR",
        amount=400.0,
        days_to_deadline=0,
        tracking_delivered=True,
        address_match=True,
    )
    rules = evaluate_deterministic_rules(inp)
    assert rules.deadline_expired is True
    dec = compute_final_decision(inp, rules, None)
    assert dec["verdict"] == "accept"
    assert dec["p_win"] <= 0.05


def test_pod_image_validation_and_multimodal_payload():
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(10, 120, 220)).save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    data_url = f"data:image/png;base64,{b64}"
    ok, err = validate_pod_image_data_url(data_url)
    assert ok is True and err == ""

    bad_ok, _ = validate_pod_image_data_url("data:image/svg+xml;base64,PHN2Zz4=")
    assert bad_ok is False

    inp = DisputeInput(
        platform="shopify",
        reason_code="product_not_received",
        currency="EUR",
        amount=185.0,
        tracking_delivered=True,
        address_match=True,
        has_pod_image=True,
    )
    rules = evaluate_deterministic_rules(inp)
    path, payload = build_reax_payload(inp, rules, "reax-1.5", pod_image_data_url=data_url)
    assert path == "/v1/multimodal"
    assert payload["model"] == "reax-1.5"
    assert len(payload["questions"]) == 3
    assert len(payload["images"]) == 1


def test_api_check_rate_limit_and_webhook_auth(client: TestClient):
    payload = {
        "platform": "stripe",
        "reason_code": "fraudulent",
        "currency": "EUR",
        "amount": 250.0,
        "days_to_deadline": 10,
        "avs_match": True,
        "cvv_match": True,
        "policy_disclosed": True,
        "support_chat": "Customer confirmed order via email.",
        "usage_and_tracking": "12 logins after purchase.",
    }
    for i in range(3):
        r = client.post("/api/check", json=payload, headers={"X-ChargeGate-Test": "1"})
        assert r.status_code == 200
        body = r.json()
        assert body["quota"]["free_remaining"] == 2 - i
        # Unconfigured DM key must honestly report unconfigured, never fake OK
        assert body["ai"]["status"] == "unconfigured"

    r4 = client.post("/api/check", json=payload, headers={"X-ChargeGate-Test": "1"})
    assert r4.status_code == 429
    assert r4.json()["error"] == "free_limit_reached"

    # Webhook requires valid API key
    rw = client.post("/api/webhooks/dispute", json={"type": "charge.dispute.created", "data": {"object": {"amount": 15000, "reason": "fraudulent"}}})
    assert rw.status_code == 401
