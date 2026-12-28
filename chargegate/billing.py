"""Live Stripe Checkout, session verification, billing portal, and webhook verification."""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

import httpx

from chargegate.config import Settings

STRIPE_API = "https://api.stripe.com/v1"


PLANS: dict[str, dict[str, Any]] = {
    "starter": {
        "id": "starter",
        "name": "ChargeGate Starter",
        "price_eur": 59,
        "limit_label": "Up to 200 dispute pre-checks / month",
        "submit_message": "EUR 59/month net plus applicable VAT. 0% success fee, up to 200 dispute pre-checks/month, EU-TEE reax-1.5 + webhook API. Cancel anytime in the billing portal.",
    },
    "agency": {
        "id": "agency",
        "name": "ChargeGate Agency / Multi-Store",
        "price_eur": 149,
        "limit_label": "Up to 1,000 dispute pre-checks / month · Multi-store",
        "submit_message": "EUR 149/month net plus applicable VAT. 0% success fee, up to 1,000 dispute pre-checks/month across unlimited Stripe & Shopify stores. Cancel anytime in the billing portal.",
    },
}


async def create_checkout_session(settings: Settings, plan_id: str) -> dict[str, Any]:
    """Create a real Stripe Subscription Checkout Session."""
    if plan_id not in PLANS:
        raise ValueError("Unknown plan.")
    if not settings.stripe_secret_key:
        raise RuntimeError("Stripe billing is not configured on this server.")
    price_id = settings.stripe_price_agency if plan_id == "agency" else settings.stripe_price_starter
    if not price_id:
        raise RuntimeError(f"Stripe price ID for plan '{plan_id}' is not configured.")

    plan = PLANS[plan_id]
    form_data: dict[str, Any] = {
        "mode": "subscription",
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": "1",
        "allow_promotion_codes": "true",
        "automatic_tax[enabled]": "true",
        "tax_id_collection[enabled]": "true",
        "billing_address_collection": "required",
        "custom_text[submit][message]": plan["submit_message"],
        "metadata[app]": "chargegate",
        "metadata[plan]": plan_id,
        "subscription_data[metadata][app]": "chargegate",
        "subscription_data[metadata][plan]": plan_id,
        "success_url": f"{settings.app_base_url}/checkout/success?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{settings.app_base_url}/checkout/cancel",
    }

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"{STRIPE_API}/checkout/sessions",
            data=form_data,
            auth=(settings.stripe_secret_key, ""),
        )
    if resp.status_code >= 400:
        detail = "Stripe Checkout could not be started."
        try:
            err = resp.json().get("error", {})
            if err.get("message"):
                detail = err["message"]
        except Exception:
            pass
        raise RuntimeError(detail)
    return resp.json()


async def retrieve_checkout_session(settings: Settings, session_id: str) -> dict[str, Any]:
    if not settings.stripe_secret_key:
        raise RuntimeError("Stripe billing is not configured.")
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            f"{STRIPE_API}/checkout/sessions/{session_id}",
            auth=(settings.stripe_secret_key, ""),
        )
    if resp.status_code >= 400:
        raise RuntimeError("Could not verify Stripe Checkout Session.")
    return resp.json()


async def create_billing_portal_session(settings: Settings, customer_id: str) -> dict[str, Any]:
    if not settings.stripe_secret_key:
        raise RuntimeError("Stripe billing is not configured.")
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"{STRIPE_API}/billing_portal/sessions",
            data={
                "customer": customer_id,
                "return_url": f"{settings.app_base_url}/pricing",
            },
            auth=(settings.stripe_secret_key, ""),
        )
    if resp.status_code >= 400:
        raise RuntimeError("Could not create Stripe Billing Portal session.")
    return resp.json()


def verify_stripe_webhook_signature(payload: bytes, sig_header: str, secret: str, tolerance: int = 300) -> bool:
    """Verify Stripe-Signature HMAC-SHA256 header."""
    if not sig_header or not secret:
        return False
    parts = {}
    v1_sigs: list[str] = []
    for item in sig_header.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k == "v1":
                v1_sigs.append(v)
            else:
                parts[k] = v
    ts_str = parts.get("t")
    if not ts_str or not v1_sigs:
        return False
    try:
        ts = int(ts_str)
    except ValueError:
        return False
    if abs(int(time.time()) - ts) > tolerance:
        return False
    signed_payload = f"{ts}.".encode("utf-8") + payload
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in v1_sigs)
