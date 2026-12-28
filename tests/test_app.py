"""Comprehensive unit & integration tests covering all ChargeGate features and critic-r1 regressions."""

from __future__ import annotations

import base64
import io
import tempfile
import time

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
from chargegate.store import Store


@pytest.fixture()
def env_and_client(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setenv("DATA_DIR", tmp)
        monkeypatch.setenv("DATABASE_URL", "")
        monkeypatch.setenv("DM_API_KEY", "")
        monkeypatch.setenv("STRIPE_SECRET_KEY", "")
        monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "")
        monkeypatch.setenv("FREE_DAILY_LIMIT", "3")
        monkeypatch.setenv("FREE_SAMPLE_DAILY_LIMIT", "3")
        monkeypatch.setenv("SESSION_SECRET", "test-salt-12345")
        app = create_app()
        with TestClient(app) as tc:
            yield tmp, tc


def test_ssr_seo_headers_head_and_zero_cookies(env_and_client):
    _, client = env_and_client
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
        assert 'property="og:image"' in html
        assert "DE296812612" in html
        assert "Most Popular" not in html
        assert "Why merchants switch" not in html
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("x-frame-options") == "DENY"
        assert "max-age=31536000" in (res.headers.get("strict-transport-security") or "")
        assert "set-cookie" not in {k.lower() for k in res.headers.keys()}

        hres = client.head(path, headers={"X-ChargeGate-Test": "1"})
        assert hres.status_code == 200

    assert client.get("/sitemap.xml").status_code == 200
    assert client.get("/robots.txt").status_code == 200
    assert client.get("/healthz").json()["status"] == "ok"
    assert client.get("/llms.txt").status_code == 200
    assert client.get("/favicon.ico", follow_redirects=False).status_code == 301
    assert client.get("/openapi.json").status_code == 404

    nf = client.get("/does-not-exist-404", headers={"X-ChargeGate-Test": "1"})
    assert nf.status_code == 404
    assert "Open Free Evidence Checker" in nf.text

    # M5/Minor5: /checkout/success without session must NOT say "Subscription Active"
    cs = client.get("/checkout/success", headers={"X-ChargeGate-Test": "1"})
    assert cs.status_code == 200
    assert "Checkout Session Not Verified" in cs.text
    assert "Subscription Active" not in cs.text


def test_strict_visa_ce3_rules_and_field_name():
    # Visa 10.4 + >=2 prior + IP & Device + real logs -> Qualified
    ce3 = SAMPLE_CASES["fraudulent_ce3"]
    inp = DisputeInput(
        platform="stripe",
        card_network="visa",
        reason_code="fraudulent",
        currency="EUR",
        amount=289.0,
        ce3_prior_tx_count=2,
        ce3_match_ip=True,
        ce3_match_device=True,
        ce3_match_account=True,
        support_chat=ce3["support_chat"],
        usage_and_tracking=ce3["usage_and_tracking"],
    )
    rules = evaluate_deterministic_rules(inp)
    assert rules.ce3_qualified is True
    assert any(c.stripe_field == "evidence.enhanced_evidence.visa_compelling_evidence_3" for c in rules.checks)

    # Mastercard must NOT qualify for Visa CE 3.0
    mc = DisputeInput(
        platform="stripe",
        card_network="mastercard",
        reason_code="fraudulent",
        currency="EUR",
        amount=289.0,
        ce3_prior_tx_count=2,
        ce3_match_ip=True,
        ce3_match_device=True,
        support_chat=ce3["support_chat"],
        usage_and_tracking=ce3["usage_and_tracking"],
    )
    assert evaluate_deterministic_rules(mc).ce3_qualified is False

    # 2 secondary elements only (Account + Shipping, NO IP/Device) must NOT qualify
    weak_el = DisputeInput(
        platform="stripe",
        card_network="visa",
        reason_code="fraudulent",
        currency="EUR",
        amount=289.0,
        ce3_prior_tx_count=2,
        ce3_match_ip=False,
        ce3_match_device=False,
        ce3_match_account=True,
        ce3_match_shipping=True,
        support_chat=ce3["support_chat"],
        usage_and_tracking=ce3["usage_and_tracking"],
    )
    assert evaluate_deterministic_rules(weak_el).ce3_qualified is False

    # Empty evidence text must NOT qualify even with 2/2 checkboxes
    empty_txt = DisputeInput(
        platform="stripe",
        card_network="visa",
        reason_code="fraudulent",
        currency="EUR",
        amount=289.0,
        ce3_prior_tx_count=2,
        ce3_match_ip=True,
        ce3_match_device=True,
    )
    assert evaluate_deterministic_rules(empty_txt).ce3_qualified is False


def test_pod_no_substring_false_positives():
    # M4: "No signature obtained and POD unavailable" and "podcast" must NOT pass POD check
    inp = DisputeInput(
        platform="shopify",
        reason_code="product_not_received",
        currency="EUR",
        amount=185.0,
        tracking_delivered=True,
        address_match=True,
        pod_or_signature_attached=False,
        support_chat="Customer mentioned a podcast episode. No signature obtained and POD unavailable.",
        usage_and_tracking="Delivered without signature.",
    )
    rules = evaluate_deterministic_rules(inp)
    pod_check = next(c for c in rules.checks if c.key == "pod")
    assert pod_check.status == "warn"


def test_negative_ev_branch_and_clean_issuer_dossier():
    # M1 & R3-Minor 4: ops=80, amt=100, avs+cvv matched has negative EV even at reachable max -> MUST return accept
    inp = DisputeInput(
        platform="stripe",
        reason_code="fraudulent",
        currency="EUR",
        amount=100.0,
        ops_cost=80.0,
        counter_fee=20.0,
        days_to_deadline=7,
        avs_match=True,
        cvv_match=True,
        support_chat="Short confirmation note from billing email on file.",
        usage_and_tracking="Login IP 10.0.0.1 recorded twice after purchase.",
    )
    rules = evaluate_deterministic_rules(inp)
    dec = compute_final_decision(inp, rules, None)
    assert dec["verdict"] == "accept"
    # Minor 8: Part B clean issuer submission must NOT contain internal P(win) or CVV=No
    part_b = dec["dossier_markdown"].split("## Part B")[1]
    assert "P(win)" not in part_b
    assert "CVV match=No" not in part_b
    assert "3DS=No" not in part_b


def test_r3_n3_attainable_ev_with_mocked_ai_gaps():
    # Critic R3 Major N3: mocked AI gap on amount=100, counter_fee=20, AVS+CVV true, no CE3/3DS (max reachable p=0.784 -> 74.08 before ops).
    # ops_cost 50..70 CAN become profitable if gap closed -> collect_more; ops_cost 75..89 CANNOT -> accept!
    ai_with_gap = {
        "status": "ok",
        "model": "reax-1.5",
        "tier": "EU",
        "execution_region": "eu-fin",
        "answers": {
            "evidence_strength": {"noul": 0.42},
            "dispute_outcome": {"score": 1},
            "critical_gap": {"choice": "missing_delivery_or_usage_proof", "confidence": 0.55},
        },
    }
    for ops in (50.0, 60.0, 70.0):
        inp = DisputeInput(
            platform="stripe",
            reason_code="fraudulent",
            currency="EUR",
            amount=100.0,
            ops_cost=ops,
            counter_fee=20.0,
            days_to_deadline=7,
            avs_match=True,
            cvv_match=True,
            support_chat="Short confirmation note from billing email on file.",
            usage_and_tracking="Login IP 10.0.0.1 recorded twice after purchase.",
        )
        dec = compute_final_decision(inp, evaluate_deterministic_rules(inp), ai_with_gap)
        assert dec["verdict"] == "collect_more", f"Expected collect_more for ops={ops}, got {dec['verdict']}"

    for ops in (75.0, 80.0, 89.0):
        inp = DisputeInput(
            platform="stripe",
            reason_code="fraudulent",
            currency="EUR",
            amount=100.0,
            ops_cost=ops,
            counter_fee=20.0,
            days_to_deadline=7,
            avs_match=True,
            cvv_match=True,
            support_chat="Short confirmation note from billing email on file.",
            usage_and_tracking="Login IP 10.0.0.1 recorded twice after purchase.",
        )
        dec = compute_final_decision(inp, evaluate_deterministic_rules(inp), ai_with_gap)
        assert dec["verdict"] == "accept", f"Expected accept for ops={ops}, got {dec['verdict']}"
        assert not any("submit" in a.lower() for a in dec["action_items"])


def test_r3_nonfinite_and_malformed_inputs(env_and_client):
    tmp, client = env_and_client
    # R3-Minor 1: Public /api/check rejects NaN / Infinity / 1e999 with 422 (never 500)
    for raw_body in [
        '{"amount": 100, "ops_cost": NaN, "reason_code": "fraudulent"}',
        '{"amount": 100, "ops_cost": 1e999, "reason_code": "fraudulent"}',
        '{"amount": NaN, "reason_code": "fraudulent"}',
        '{"amount": 100, "counter_fee": Infinity, "reason_code": "fraudulent"}',
    ]:
        r = client.post(
            "/api/check",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-ChargeGate-Test": "1"},
        )
        assert r.status_code == 422, f"Expected 422 for {raw_body}, got {r.status_code}"

    # R3-Minor 2: REST API rejects OverflowError, non-finite due_by/ints, non-dict card with 400 (never 500)
    store = Store(tmp, "test-salt-12345")
    raw_key, _ = store.create_or_get_pro_key(
        stripe_session_id="cs_r3_m2",
        stripe_customer_id="cus_r3_m2",
        stripe_subscription_id=None,
        plan="starter",
    )
    huge_int = "9" * 400
    for raw_body in [
        '{"amount": 100, "reason_code": "fraudulent", "days_to_deadline": Infinity}',
        '{"amount": 100, "reason_code": "fraudulent", "ce3_prior_tx_count": 1e999}',
        f'{{"amount": {huge_int}, "reason_code": "fraudulent"}}',
        f'{{"amount": 100, "ops_cost": {huge_int}, "reason_code": "fraudulent"}}',
        '{"amount": 100, "reason_code": "fraudulent", "payment_method_details": {"card": "visa"}}',
        '{"amount": 100, "reason_code": "fraudulent", "evidence_details": {"due_by": NaN}}',
        '{"amount": 100, "reason_code": "fraudulent", "evidence_details": {"due_by": Infinity}}',
    ]:
        r = client.post(
            "/api/v1/disputes/check",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-API-Key": raw_key},
        )
        if "payment_method_details" in raw_body:
            # Non-dict card safely falls back to default card_network without crashing
            assert r.status_code == 200, f"Expected 200 for string card fallback, got {r.status_code}"
        else:
            assert r.status_code == 400, f"Expected 400 for {raw_body[:60]}, got {r.status_code}"


def test_sample_vs_custom_quotas_and_monthly_plan_limit(env_and_client):
    tmp, client = env_and_client
    s = SAMPLE_CASES["fraudulent_ce3"]
    sample_payload = {
        "platform": s["platform"],
        "card_network": s["card_network"],
        "reason_code": s["reason_code"],
        "currency": s["currency"],
        "amount": s["amount"],
        "days_to_deadline": s["days_to_deadline"],
        "support_chat": s["support_chat"],
        "usage_and_tracking": s["usage_and_tracking"],
        "sample_id": "fraudulent_ce3",
    }
    # Running a sample does NOT consume the custom quota
    rs = client.post("/api/check", json=sample_payload, headers={"X-ChargeGate-Test": "1"})
    assert rs.status_code == 200
    assert rs.json()["quota"]["bucket"] == "sample"
    assert rs.json()["quota"]["free_remaining"] == 3
    assert "set-cookie" not in {k.lower() for k in rs.headers.keys()}

    custom_payload = {**sample_payload, "sample_id": None, "support_chat": "Custom merchant chat 12345678901234567890"}
    for i in range(3):
        r = client.post("/api/check", json=custom_payload, headers={"X-ChargeGate-Test": "1"})
        assert r.status_code == 200
        assert r.json()["quota"]["free_remaining"] == 2 - i
    assert client.post("/api/check", json=custom_payload, headers={"X-ChargeGate-Test": "1"}).status_code == 429

    # M5: Monthly Starter plan limit (200) strictly enforced
    store = Store(tmp, "test-salt-12345")
    raw_key, rec = store.create_or_get_pro_key(
        stripe_session_id="cs_test_starter_limit",
        stripe_customer_id="cus_test1",
        stripe_subscription_id=None,
        plan="starter",
    )
    assert raw_key and rec["monthly_limit"] == 200
    acc = store.verify_api_key(raw_key)
    # Fast-forward usage to 199
    for _ in range(199):
        store.increment_monthly_usage(acc["key_hash"])
    r200 = client.post("/api/check", json=custom_payload, headers={"X-API-Key": raw_key, "X-ChargeGate-Test": "1"})
    assert r200.status_code == 200
    assert r200.json()["quota"]["monthly_used"] == 200
    r201 = client.post("/api/check", json=custom_payload, headers={"X-API-Key": raw_key, "X-ChargeGate-Test": "1"})
    assert r201.status_code == 429
    assert r201.json()["error"] == "monthly_limit_reached"


def test_rest_api_validation_due_by_and_security(env_and_client):
    tmp, client = env_and_client
    store = Store(tmp, "test-salt-12345")
    raw_key, _ = store.create_or_get_pro_key(
        stripe_session_id="cs_test_rest",
        stripe_customer_id="cus_test2",
        stripe_subscription_id=None,
        plan="starter",
    )

    # Unauthorized -> 401
    assert client.post("/api/v1/disputes/check", json={"amount": 100, "reason_code": "fraudulent"}).status_code == 401
    # Bad non-numeric amount -> 400 (never 500)
    r_bad_amt = client.post(
        "/api/v1/disputes/check",
        json={"amount": "not-a-number", "reason_code": "fraudulent"},
        headers={"X-API-Key": raw_key},
    )
    assert r_bad_amt.status_code == 400
    # Unknown reason -> 400
    r_bad_rc = client.post(
        "/api/v1/disputes/check",
        json={"amount": 100, "reason_code": "made_up_reason"},
        headers={"X-API-Key": raw_key},
    )
    assert r_bad_rc.status_code == 400
    # Valid Stripe event envelope parses due_by dynamically
    due_in_5d = int(time.time()) + 5 * 86400
    r_ok = client.post(
        "/api/v1/disputes/check",
        json={
            "type": "charge.dispute.created",
            "data": {
                "object": {
                    "id": "dp_live_1",
                    "amount": 18500,
                    "currency": "eur",
                    "reason": "product_not_received",
                    "evidence_details": {"due_by": due_in_5d},
                }
            },
        },
        headers={"X-API-Key": raw_key},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["amount"] == 185.0
    assert any("5 days remaining" in c["detail"] for c in body["checks"])

    # Stripe webhook fails closed when STRIPE_WEBHOOK_SECRET unset
    assert client.post("/api/webhooks/stripe", json={"type": "customer.subscription.deleted"}).status_code == 503
    # /api/track rejects unlisted events
    assert client.post("/api/track", json={"event": "evil_spam", "page": "/spam"}).status_code == 400

    # N5 & Minors 2-5: bare Stripe dispute object converts minor units, reads card brand, accepts unrecognized, rejects NaN/neg/str bools
    r_bare = client.post(
        "/api/v1/disputes/check",
        json={
            "object": "dispute",
            "id": "dp_bare_1",
            "amount": 28900,
            "currency": "gbp",
            "reason": "unrecognized",
            "payment_method_details": {"card": {"brand": "mastercard"}},
            "avs_match": "false",
        },
        headers={"X-API-Key": raw_key},
    )
    assert r_bare.status_code == 200
    bare_body = r_bare.json()
    assert bare_body["amount"] == 289.0
    assert bare_body["card_network"] == "mastercard"
    assert bare_body["dispute_fee_sunk"] == 20.0
    assert bare_body["counter_fee"] == 20.0

    for bad_payload in [
        {"amount": 100, "reason_code": "fraudulent", "ops_cost": "abc"},
        {"amount": 100, "reason_code": "fraudulent", "counter_fee": -500},
        {"amount": 100, "reason_code": "fraudulent", "ce3_prior_tx_count": "x"},
    ]:
        assert client.post("/api/v1/disputes/check", json=bad_payload, headers={"X-API-Key": raw_key}).status_code == 400


def test_n1_n2_subscription_recovery_portal_and_plan_sync(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setenv("DATA_DIR", tmp)
        monkeypatch.setenv("DATABASE_URL", "")
        monkeypatch.setenv("DM_API_KEY", "")
        monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
        monkeypatch.setenv("STRIPE_PRICE_STARTER", "price_starter_1")
        monkeypatch.setenv("STRIPE_PRICE_AGENCY", "price_agency_1")
        monkeypatch.setenv("SESSION_SECRET", "test-salt-n1n2")

        fake_sub = {"status": "past_due", "items": {"data": [{"price": {"id": "price_starter_1"}}]}}

        async def fake_retrieve_sub(_settings, _sub_id):
            return fake_sub

        async def fake_portal(_settings, customer_id):
            return {"url": f"https://billing.stripe.com/session/{customer_id}"}

        import chargegate.app as app_mod

        monkeypatch.setattr(app_mod, "retrieve_subscription", fake_retrieve_sub)
        monkeypatch.setattr(app_mod, "create_billing_portal_session", fake_portal)

        app = app_mod.create_app()
        store = Store(tmp, "test-salt-n1n2")
        raw_key, _ = store.create_or_get_pro_key(
            stripe_session_id="cs_n1",
            stripe_customer_id="cus_n1",
            stripe_subscription_id="sub_n1",
            plan="starter",
        )
        # Force stale check timestamp and inactive flag
        acc = store.lookup_api_key_any_status(raw_key)
        store.update_sub_check(acc["key_hash"], False)

        with TestClient(app) as tc:
            # Inactive key can still open Billing Portal (N1)
            rp = tc.post("/api/billing-portal", headers={"X-API-Key": raw_key})
            assert rp.status_code == 200
            assert "cus_n1" in rp.json()["portal_url"]

            # past_due grace period reactivates key on Stripe check (N1)
            payload = {"platform": "stripe", "reason_code": "fraudulent", "currency": "EUR", "amount": 200.0, "support_chat": "test " * 10}
            r1 = tc.post("/api/check", json=payload, headers={"X-API-Key": raw_key, "X-ChargeGate-Test": "1"})
            assert r1.status_code == 200
            assert r1.json()["quota"]["monthly_limit"] == 200

            # Switching subscription price to Agency syncs plan & limit to 1,000 (N2)
            fake_sub["status"] = "active"
            fake_sub["items"]["data"][0]["price"]["id"] = "price_agency_1"
            # Mark inactive to force immediate recheck
            store.update_sub_check(acc["key_hash"], False)
            r2 = tc.post("/api/check", json=payload, headers={"X-API-Key": raw_key, "X-ChargeGate-Test": "1"})
            assert r2.status_code == 200
            assert r2.json()["quota"]["tier"] == "agency"
            assert r2.json()["quota"]["monthly_limit"] == 1000

            # Canceled subscription revokes access cleanly
            fake_sub["status"] = "canceled"
            store.update_sub_check(acc["key_hash"], False)
            r3 = tc.post("/api/check", json=payload, headers={"X-API-Key": raw_key, "X-ChargeGate-Test": "1"})
            assert r3.status_code == 401
            # Even when canceled, Billing Portal stays accessible
            assert tc.post("/api/billing-portal", headers={"X-API-Key": raw_key}).status_code == 200


def test_n3_n4_negative_ev_accept_and_no_false_delivery_claim():
    # N3: amount <= ops_cost MUST return ACCEPT (even if evidence is complete) and NEVER say "submit"
    inp_unprof = DisputeInput(
        platform="stripe",
        reason_code="fraudulent",
        currency="EUR",
        amount=100.0,
        ops_cost=150.0,
        counter_fee=20.0,
        days_to_deadline=10,
        avs_match=True,
        cvv_match=True,
        support_chat="Customer confirmed purchase via billing email on 2026-12-03.",
        usage_and_tracking="42 logins after purchase.",
    )
    dec_u = compute_final_decision(inp_unprof, evaluate_deterministic_rules(inp_unprof), None)
    assert dec_u["verdict"] == "accept"
    assert not any("submit" in a.lower() for a in dec_u["action_items"])

    # N3: EV <= 0 with no closable gap -> ACCEPT
    inp_neg = DisputeInput(
        platform="stripe",
        reason_code="fraudulent",
        currency="EUR",
        amount=100.0,
        ops_cost=80.0,
        counter_fee=20.0,
        days_to_deadline=10,
        avs_match=True,
        cvv_match=True,
        support_chat="Customer confirmed purchase via billing email on 2026-12-03.",
        usage_and_tracking="42 logins after purchase.",
    )
    dec_n = compute_final_decision(inp_neg, evaluate_deterministic_rules(inp_neg), None)
    assert dec_n["verdict"] == "accept"
    assert not any("Package is complete" in a for a in dec_n["action_items"])

    # N4: Default SaaS sample must NOT claim a physical delivery destination matched
    s = SAMPLE_CASES["fraudulent_ce3"]
    inp_saas = DisputeInput(
        platform=s["platform"],
        card_network=s["card_network"],
        reason_code=s["reason_code"],
        currency=s["currency"],
        amount=s["amount"],
        avs_match=s["avs_match"],
        cvv_match=s["cvv_match"],
        tracking_delivered=s["tracking_delivered"],
        address_match=s["address_match"],
        policy_disclosed=s["policy_disclosed"],
        ce3_prior_tx_count=s["ce3_prior_tx_count"],
        ce3_match_ip=s["ce3_match_ip"],
        ce3_match_device=s["ce3_match_device"],
        ce3_match_account=s["ce3_match_account"],
        ce3_match_email=s["ce3_match_email"],
        support_chat=s["support_chat"],
        usage_and_tracking=s["usage_and_tracking"],
    )
    dec_s = compute_final_decision(inp_saas, evaluate_deterministic_rules(inp_saas), None)
    assert "delivery destination" not in dec_s["dossier_markdown"]
    assert "issuer_document" in dec_s
    assert len(dec_s["issuer_document"]["sections"]) >= 2


def test_r4_positive_ev_never_accepts_and_4000_case_invariants():
    import random

    # Critic R4 live repro: EUR 1000 PNR, 1 day left, tracking+POD, missing address_match -> MUST submit (not accept)
    inp_1d = DisputeInput(
        platform="stripe",
        card_network="visa",
        reason_code="product_not_received",
        currency="EUR",
        amount=1000.0,
        counter_fee=20.0,
        ops_cost=15.0,
        days_to_deadline=1,
        tracking_delivered=True,
        pod_or_signature_attached=True,
        address_match=False,
        support_chat="Carrier confirms delivery on Dec 20 with signed POD document.",
        usage_and_tracking="DHL tracking delivered Dec 20 with signature.",
    )
    ai_strong = {
        "status": "ok",
        "model": "reax-1.5",
        "tier": "EU",
        "execution_region": "eu-fin",
        "answers": {
            "evidence_strength": {"noul": 0.81},
            "dispute_outcome": {"score": 3},
            "critical_gap": {"choice": "none_ready_to_submit", "confidence": 0.72},
        },
    }
    dec_1d = compute_final_decision(inp_1d, evaluate_deterministic_rules(inp_1d), ai_strong)
    assert dec_1d["verdict"] == "submit"
    assert dec_1d["verdict_label"] == "SUBMIT WITH CURRENT EVIDENCE"
    assert dec_1d["ev_net"] > 500
    assert any("Add if you can before cutoff" in a for a in dec_1d["action_items"])

    # Critic R4 10-day EUR 1000 fraud case (AI off, AI 0.5, AI 0.7) -> MUST submit
    inp_10d = DisputeInput(
        platform="stripe",
        card_network="visa",
        reason_code="fraudulent",
        currency="EUR",
        amount=1000.0,
        counter_fee=20.0,
        ops_cost=15.0,
        days_to_deadline=10,
        avs_match=True,
        cvv_match=True,
        support_chat="Customer confirmed workspace upgrade from billing email.",
        usage_and_tracking="15 authenticated logins after purchase date.",
    )
    rules_10d = evaluate_deterministic_rules(inp_10d)
    assert compute_final_decision(inp_10d, rules_10d, None)["verdict"] == "submit"
    for noul in (0.5, 0.7):
        ai_mid = {
            "status": "ok",
            "answers": {
                "evidence_strength": {"noul": noul},
                "dispute_outcome": {"score": 2},
                "critical_gap": {"choice": "none_ready_to_submit", "confidence": 0.6},
            },
        }
        assert compute_final_decision(inp_10d, rules_10d, ai_mid)["verdict"] == "submit"

    # R4 Minor 2: contradiction with positive EV still accepts and explains contradiction overrides EV
    ai_contra = {
        "status": "ok",
        "answers": {
            "evidence_strength": {"noul": 0.25},
            "dispute_outcome": {"score": 1},
            "critical_gap": {"choice": "contradiction_in_support_chat", "confidence": 0.85},
        },
    }
    dec_c = compute_final_decision(inp_10d, rules_10d, ai_contra)
    assert dec_c["verdict"] == "accept"
    assert dec_c["ev_net"] > 0
    assert "overrides the positive EV" in dec_c["verdict_reason"]

    # Randomized 4,000-case invariant check across all reason codes, deadlines, amounts, fees, and AI outcomes
    rng = random.Random(20261228)
    reasons = ["fraudulent", "product_not_received", "product_unacceptable", "subscription_canceled", "credit_not_processed", "duplicate"]
    gaps = [None, "none_ready_to_submit", "missing_delivery_or_usage_proof", "missing_policy_or_consent_proof", "contradiction_in_support_chat", "weak_rebuttal_narrative"]
    for _ in range(4000):
        inp = DisputeInput(
            platform=rng.choice(["stripe", "shopify"]),
            card_network=rng.choice(["visa", "mastercard", "amex", "other"]),
            reason_code=rng.choice(reasons),
            currency=rng.choice(["EUR", "USD", "GBP"]),
            amount=rng.choice([10.0, 29.0, 50.0, 100.0, 185.0, 300.0, 1000.0, 5000.0]),
            counter_fee=rng.choice([0.0, 15.0, 20.0, 50.0]),
            ops_cost=rng.choice([0.0, 10.0, 15.0, 50.0, 75.0, 80.0, 120.0]),
            days_to_deadline=rng.choice([0, 1, 2, 3, 7, 14]),
            avs_match=rng.choice([True, False]),
            cvv_match=rng.choice([True, False]),
            three_ds_authenticated=rng.choice([True, False]),
            tracking_delivered=rng.choice([True, False]),
            address_match=rng.choice([True, False]),
            policy_disclosed=rng.choice([True, False]),
            pod_or_signature_attached=rng.choice([True, False]),
            ce3_prior_tx_count=rng.choice([0, 1, 2, 3]),
            ce3_match_ip=rng.choice([True, False]),
            ce3_match_device=rng.choice([True, False]),
            ce3_match_account=rng.choice([True, False]),
            ce3_match_email=rng.choice([True, False]),
            support_chat="" if rng.random() < 0.35 else "Customer correspondence record spanning more than 25 chars.",
            usage_and_tracking="" if rng.random() < 0.35 else "Account usage and carrier tracking log over 25 chars.",
        )
        rules = evaluate_deterministic_rules(inp)
        ai_res = None
        if rng.random() < 0.75:
            ai_res = {
                "status": "ok",
                "answers": {
                    "evidence_strength": {"noul": round(rng.random(), 2)},
                    "dispute_outcome": {"score": rng.randint(0, 4)},
                    "critical_gap": {"choice": rng.choice(gaps), "confidence": 0.7},
                },
            }
        dec = compute_final_decision(inp, rules, ai_res)
        v = dec["verdict"]
        ev = dec["ev_net"]
        contra = bool(ai_res and ai_res["answers"]["critical_gap"]["choice"] == "contradiction_in_support_chat")
        if v == "submit":
            assert ev > 0 and not rules.deadline_expired and not contra
        elif v == "accept" and ev > 0:
            assert rules.deadline_expired or contra
        if v == "accept":
            assert not any("submit" in a.lower() for a in dec["action_items"])


def test_pod_image_validation_and_multimodal_payload():
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(10, 120, 220)).save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    data_url = f"data:image/png;base64,{b64}"
    assert validate_pod_image_data_url(data_url) == (True, "")
    assert validate_pod_image_data_url("data:image/svg+xml;base64,PHN2Zz4=")[0] is False

    inp = DisputeInput(platform="shopify", reason_code="product_not_received", currency="EUR", amount=185.0, has_pod_image=True)
    path, payload = build_reax_payload(inp, evaluate_deterministic_rules(inp), "reax-1.5", pod_image_data_url=data_url)
    assert path == "/v1/multimodal"
    assert len(payload["questions"]) == 3
    assert len(payload["images"]) == 1


def test_older_host_redirects_pages_but_serves_api_and_checkout(env_and_client):
    _, client = env_and_client
    old = {"Host": "chargegate.app.mintapis.com", "X-ChargeGate-Test": "1"}
    r = client.get("/pricing?a=1", headers=old, follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "https://chargegate.decisionmodels.io/pricing?a=1"
    assert client.get("/healthz", headers=old, follow_redirects=False).status_code == 200
    assert client.get("/checkout/success?session_id=x", headers=old, follow_redirects=False).status_code == 200
    assert client.get("/checkout/cancel", headers=old, follow_redirects=False).status_code == 200
    for path in ("/api/v1/disputes/check", "/api/webhooks/dispute", "/api/webhooks/stripe", "/api/billing-portal"):
        assert client.post(path, headers=old, json={}, follow_redirects=False).status_code in (400, 401, 422, 503)
    assert "chargegate.app.mintapis.com" not in client.get("/pricing", headers={"X-ChargeGate-Test": "1"}).text
