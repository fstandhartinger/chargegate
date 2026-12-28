"""FastAPI web application for ChargeGate (SSR + API + Stripe Checkout + SEO)."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from chargegate import __version__
from chargegate.billing import (
    PLANS,
    create_billing_portal_session,
    create_checkout_session,
    retrieve_checkout_session,
    verify_stripe_webhook_signature,
)
from chargegate.config import get_settings
from chargegate.dm_client import evaluate_with_reax, validate_pod_image_data_url
from chargegate.engine import (
    REASON_SPECS,
    SAMPLE_CASES,
    DisputeInput,
    Platform,
    ReasonCode,
    compute_final_decision,
    evaluate_deterministic_rules,
)
from chargegate.store import Store

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "templates"))

BOT_TOKENS = ("bot", "crawler", "spider", "headless", "playwright", "puppeteer", "curl", "python-httpx", "wget")


class CheckRequest(BaseModel):
    platform: Platform = "stripe"
    reason_code: ReasonCode = "fraudulent"
    currency: Literal["EUR", "USD", "GBP"] = "EUR"
    amount: float = Field(..., gt=0, le=250_000)
    dispute_fee: float = Field(15.0, ge=0, le=500)
    counter_fee: float = Field(0.0, ge=0, le=500)
    ops_cost: float = Field(15.0, ge=0, le=1000)
    days_to_deadline: int = Field(10, ge=0, le=120)
    avs_match: bool = False
    cvv_match: bool = False
    three_ds_authenticated: bool = False
    tracking_delivered: bool = False
    address_match: bool = False
    policy_disclosed: bool = False
    ce3_prior_tx_count: int = Field(0, ge=0, le=50)
    ce3_matching_elements: int = Field(0, ge=0, le=6)
    support_chat: str = Field("", max_length=6000)
    usage_and_tracking: str = Field("", max_length=6000)
    pod_image_data_url: str | None = None


class CheckoutRequest(BaseModel):
    plan: Literal["starter", "agency"] = "starter"


class TrackRequest(BaseModel):
    event: str = Field(..., max_length=40)
    page: str = Field("/", max_length=80)


def create_app() -> FastAPI:
    settings = get_settings()
    store = Store(settings.data_dir, settings.session_secret)

    app = FastAPI(
        title="ChargeGate — Chargeback Evidence Gate for Stripe & Shopify",
        version=__version__,
        docs_url=None,
        redoc_url=None,
    )
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "img-src 'self' data: blob:; "
            "style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self' https://checkout.stripe.com https://billing.stripe.com;"
        )
        return response

    def _is_test_or_bot(request: Request) -> bool:
        if request.query_params.get("cg_test") == "1" or request.headers.get("x-chargegate-test") == "1":
            return True
        ua = (request.headers.get("user-agent") or "").lower()
        return any(tok in ua for tok in BOT_TOKENS)

    def _client_key(request: Request) -> tuple[str, str | None]:
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        ip = forwarded or (request.client.host if request.client else "unknown")
        cookie_id = request.cookies.get("cg_anon")
        new_cookie: str | None = None
        if not cookie_id or len(cookie_id) < 12:
            cookie_id = secrets.token_hex(12)
            new_cookie = cookie_id
        # Combine IP + anonymous browser token so clearing cookies alone doesn't bypass IP cap
        return f"ip:{ip}", new_cookie

    def _base_ctx(request: Request, *, title: str, description: str, path: str, json_ld: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        if not _is_test_or_bot(request):
            store.record_funnel_event("page_view", path)
        client_key, _ = _client_key(request)
        used, remaining = store.get_free_quota_status(client_key, settings.free_daily_limit)
        canonical = f"{settings.app_base_url}{path}" if path != "/" else f"{settings.app_base_url}/"
        return {
            "request": request,
            "app_name": settings.app_name,
            "base_url": settings.app_base_url,
            "canonical_url": canonical,
            "page_title": title,
            "meta_description": description,
            "current_path": path,
            "contact_email": settings.contact_email,
            "dm_configured": bool(settings.dm_api_key),
            "stripe_configured": bool(settings.stripe_secret_key and settings.stripe_price_starter),
            "free_limit": settings.free_daily_limit,
            "free_used": used,
            "free_remaining": remaining,
            "reason_specs": REASON_SPECS,
            "sample_cases": SAMPLE_CASES,
            "sample_cases_json": json.dumps(SAMPLE_CASES),
            "plans": PLANS,
            "json_ld_blocks": [json.dumps(b, ensure_ascii=False) for b in (json_ld or [])],
        }

    # --- Health & SEO technical endpoints ---

    @app.get("/healthz")
    async def healthz():
        return {
            "status": "ok",
            "app": settings.app_name,
            "version": __version__,
            "model": settings.dm_model,
            "eu_tee_configured": bool(settings.dm_api_key),
            "stripe_configured": bool(settings.stripe_secret_key and settings.stripe_price_starter),
        }

    @app.get("/robots.txt", response_class=PlainTextResponse)
    async def robots_txt():
        return (
            "User-agent: *\n"
            "Allow: /\n"
            "Disallow: /api/\n"
            "Disallow: /checkout/\n\n"
            f"Sitemap: {settings.app_base_url}/sitemap.xml\n"
        )

    @app.get("/sitemap.xml")
    async def sitemap_xml():
        pages = [
            ("/", "1.0", "weekly"),
            ("/chargeflow-alternative", "0.9", "weekly"),
            ("/stripe-smart-disputes-alternative", "0.9", "weekly"),
            ("/stripe-dispute-evidence-checklist", "0.9", "weekly"),
            ("/chargeback-win-probability-calculator", "0.9", "weekly"),
            ("/pricing", "0.8", "weekly"),
            ("/integrations", "0.7", "monthly"),
            ("/impressum", "0.3", "yearly"),
            ("/privacy", "0.3", "yearly"),
            ("/terms", "0.3", "yearly"),
            ("/dpa", "0.3", "yearly"),
        ]
        urls = "\n".join(
            f"  <url><loc>{settings.app_base_url}{p}</loc><changefreq>{freq}</changefreq><priority>{prio}</priority></url>"
            for p, prio, freq in pages
        )
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"{urls}\n"
            "</urlset>\n"
        )
        return Response(content=xml, media_type="application/xml")

    # --- Main Landing Page (Above-the-Fold Live Tool) ---

    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request):
        json_ld = [
            {
                "@context": "https://schema.org",
                "@type": "SoftwareApplication",
                "name": "ChargeGate — Chargeback Evidence Gate",
                "applicationCategory": "BusinessApplication",
                "operatingSystem": "Web",
                "url": f"{settings.app_base_url}/",
                "description": "Pre-check Stripe and Shopify dispute evidence with deterministic Visa CE 3.0 & card-network rules plus calibrated EU-TEE win probability (reax-1.5). EUR 59/month flat fee, 0% success commission.",
                "offers": [
                    {
                        "@type": "Offer",
                        "name": "Free Pre-Check",
                        "price": "0",
                        "priceCurrency": "EUR",
                        "description": "3 free Stripe/Shopify dispute evidence checks per day without signup.",
                    },
                    {
                        "@type": "Offer",
                        "name": "Starter Flatrate",
                        "price": "59",
                        "priceCurrency": "EUR",
                        "description": "0% success fee, up to 200 disputes/month, webhook API, EU-TEE zero-retention processing.",
                    },
                    {
                        "@type": "Offer",
                        "name": "Agency / Multi-Store",
                        "price": "149",
                        "priceCurrency": "EUR",
                        "description": "0% success fee, up to 1,000 disputes/month across unlimited Stripe and Shopify stores.",
                    },
                ],
            },
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": "How does ChargeGate differ from Chargeflow or Stripe Smart Disputes?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Stripe Smart Disputes charges 30% of won dispute amounts and Chargeflow charges 25% plus $29 per alert (verified public pricing, Dec 2026). ChargeGate charges a flat EUR 59/month with 0% success fee, checks your evidence before submission, flags missing Visa CE 3.0 or reason-code proof, and keeps final submission under your control.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Does ChargeGate store customer support chats or payment evidence?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "No. ChargeGate operates on a zero-retention basis: dispute text, usage logs, and optional Proof-of-Delivery photos are processed in-memory and sent to attested EU-TEE inference (reax-1.5) without storing customer content.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Does ChargeGate automatically submit disputes without my approval?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "No. ChargeGate is a merchant decision-support pre-check gate. You review the calibrated win probability, expected net recovery, and exported Stripe/Shopify dossier, then make the final human submission decision.",
                        },
                    },
                ],
            },
        ]
        ctx = _base_ctx(
            request,
            title="ChargeGate — Stripe & Shopify Chargeback Evidence Checker (0% Commission)",
            description="Pre-check Stripe & Shopify dispute evidence before submitting. Deterministic Visa CE 3.0 rules + calibrated EU-TEE win probability & EV gate. €59/mo flat vs. 25–30% commission.",
            path="/",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "index.html", ctx)

    # --- 4 Mandatory High-Intent SEO Pages ---

    @app.get("/chargeflow-alternative", response_class=HTMLResponse)
    async def seo_chargeflow_alt(request: Request):
        json_ld = [
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": "How much does Chargeflow cost compared to ChargeGate?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Chargeflow's published pricing (checked Dec 2026) is 25% of recovered dispute revenue after the initial $10,000 allowance plus $29 per alert. ChargeGate is a flat EUR 59/month with 0% success fee for up to 200 disputes/month. At 20 won EUR 150 disputes/month, 25% commission costs EUR 750/month versus EUR 59/month flat.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Why pre-check disputes instead of blind auto-submission?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Auto-submission tools often file incomplete evidence packages before your support team pulls missing carrier POD photos or login logs. ChargeGate scores your package first, tells you the exact missing Stripe/Shopify field, and calculates Expected Value (EV) so you never waste ops time on unwinnable disputes.",
                        },
                    },
                ],
            }
        ]
        ctx = _base_ctx(
            request,
            title="Chargeflow Alternative (2026): €59/mo Flat Fee vs. 25% Commission | ChargeGate",
            description="Stop giving away 25% of every won chargeback. Compare ChargeGate (€59/mo flat, 0% commission, EU-TEE zero-retention) vs. Chargeflow (25% + $29/alert) with our live savings calculator.",
            path="/chargeflow-alternative",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "seo_chargeflow.html", ctx)

    @app.get("/stripe-smart-disputes-alternative", response_class=HTMLResponse)
    async def seo_stripe_smart_alt(request: Request):
        json_ld = [
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": "What does Stripe Smart Disputes cost?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "According to Stripe's public documentation (checked Dec 2026), Stripe Smart Disputes charges 30% of the disputed amount on won disputes, in addition to Stripe's standard dispute fee. ChargeGate costs EUR 59/month flat with 0% commission.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "What evidence does Stripe Smart Disputes miss?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Stripe Smart Disputes can only use data already present in Stripe at generation time. It does not automatically evaluate your external helpdesk chats (Zendesk/Gorgias/Intercom), SaaS login logs, or carrier Proof-of-Delivery photos — which ChargeGate grades before you submit.",
                        },
                    },
                ],
            }
        ]
        ctx = _base_ctx(
            request,
            title="Stripe Smart Disputes Alternative: €59/mo Flat vs. 30% Fee | ChargeGate",
            description="Why pay Stripe Smart Disputes 30% of every won dispute? Pre-check external support chats, usage logs, Visa CE 3.0 & POD photos with ChargeGate for €59/mo flat (0% fee).",
            path="/stripe-smart-disputes-alternative",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "seo_stripe_smart.html", ctx)

    @app.get("/stripe-dispute-evidence-checklist", response_class=HTMLResponse)
    async def seo_checklist(request: Request):
        json_ld = [
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": "What qualifies for Visa Compelling Evidence 3.0 (CE 3.0)?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "For Visa 10.4 (fraudulent) disputes, CE 3.0 requires at least 2 prior undisputed transactions with the same card from 120 to 365 days before the disputed charge, sharing at least 2 matching core elements (such as IP address, device ID, account ID, or shipping address — with at least one being IP or device ID).",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Which Stripe API evidence fields matter most for Product Not Received?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Issuers prioritize shipping_tracking_number, shipping_carrier, shipping_address matching the order, shipping_documentation (signed POD or photo), and customer_communication showing delivery follow-up.",
                        },
                    },
                ],
            }
        ]
        ctx = _base_ctx(
            request,
            title="Stripe & Shopify Dispute Evidence Checklist by Reason Code (Visa CE 3.0, PNR, Subscription)",
            description="Complete 2026 Stripe & Shopify chargeback evidence checklist mapped to Visa/Mastercard reason codes, Visa CE 3.0 criteria, and exact Stripe API evidence.* fields.",
            path="/stripe-dispute-evidence-checklist",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "seo_checklist.html", ctx)

    @app.get("/chargeback-win-probability-calculator", response_class=HTMLResponse)
    async def seo_ev_calculator(request: Request):
        json_ld = [
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": "How do you calculate Expected Value (EV) for fighting a chargeback?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Since the initial Stripe dispute-received fee is already sunk once a dispute arrives, incremental EV = P(win) * Dispute Amount - (1 - P(win)) * Countered Dispute Fee - Internal Ops Cost. Fight when EV is positive and evidence gaps are closed.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "When should a merchant accept a chargeback instead of fighting it?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Accept the loss when calibrated win probability is below the break-even threshold — for example on low-ticket disputes under EUR 35 where internal ops time and any countered fee exceed expected recovery, or when support logs clearly confirm an unhonored cancellation.",
                        },
                    },
                ],
            }
        ]
        ctx = _base_ctx(
            request,
            title="Free Chargeback Win Probability & EV Calculator: Should You Fight This Dispute?",
            description="Calculate break-even win probability and expected net recovery (EV) for any Stripe or Shopify chargeback. Decide objectively between Submit, Collect More Proof, or Accept Loss.",
            path="/chargeback-win-probability-calculator",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "seo_ev_calc.html", ctx)

    # --- Pricing, Integrations, Legal, Checkout pages ---

    @app.get("/pricing", response_class=HTMLResponse)
    async def pricing_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Pricing — €59/mo Flat Fee, 0% Chargeback Commission | ChargeGate",
            description="Transparent flat-rate chargeback evidence pre-checking for Stripe & Shopify. 3 free checks/day without login, €59/mo Starter (200 disputes/mo), €149/mo Agency (1,000 disputes/mo).",
            path="/pricing",
        )
        return TEMPLATES.TemplateResponse(request, "pricing.html", ctx)

    @app.get("/integrations", response_class=HTMLResponse)
    async def integrations_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Stripe & Shopify Webhook & API Integration | ChargeGate",
            description="Connect Stripe charge.dispute.created webhooks or Shopify dispute alerts directly to ChargeGate's EU-TEE Evidence Gate API.",
            path="/integrations",
        )
        return TEMPLATES.TemplateResponse(request, "integrations.html", ctx)

    @app.get("/impressum", response_class=HTMLResponse)
    async def impressum_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Impressum (Imprint) | ChargeGate",
            description="Legal notice and provider information under § 5 DDG for ChargeGate (productivity-boost.com Betriebs UG (haftungsbeschränkt) & Co. KG, Passau).",
            path="/impressum",
        )
        return TEMPLATES.TemplateResponse(request, "legal_impressum.html", ctx)

    @app.get("/privacy", response_class=HTMLResponse)
    async def privacy_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Privacy Policy (Datenschutzerklärung) — Zero-Retention EU-TEE | ChargeGate",
            description="GDPR privacy policy for ChargeGate: zero retention of dispute text or POD images, attested EU-TEE processing via Decision Models reax-1.5, DPA/AVV available.",
            path="/privacy",
        )
        return TEMPLATES.TemplateResponse(request, "legal_privacy.html", ctx)

    @app.get("/terms", response_class=HTMLResponse)
    async def terms_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Terms of Service (AGB) | ChargeGate",
            description="B2B Terms of Service for ChargeGate dispute evidence pre-checking software. Human-in-the-loop decision support, monthly flat-rate billing via Stripe.",
            path="/terms",
        )
        return TEMPLATES.TemplateResponse(request, "legal_terms.html", ctx)

    @app.get("/dpa", response_class=HTMLResponse)
    async def dpa_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Data Processing Agreement (AVV / DPA) | ChargeGate",
            description="GDPR Art. 28 Data Processing Agreement (AVV) and EU-TEE sub-processor disclosure for ChargeGate.",
            path="/dpa",
        )
        return TEMPLATES.TemplateResponse(request, "legal_dpa.html", ctx)

    @app.get("/checkout/success", response_class=HTMLResponse)
    async def checkout_success(request: Request, session_id: str = ""):
        issued_key: str | None = None
        record: dict[str, Any] | None = None
        error_msg: str | None = None
        if session_id and settings.stripe_secret_key:
            try:
                sess = await retrieve_checkout_session(settings, session_id)
                if sess.get("payment_status") in {"paid", "no_payment_required"} or sess.get("status") == "complete":
                    plan = (sess.get("metadata") or {}).get("plan") or "starter"
                    issued_key, record = store.create_or_get_pro_key(
                        stripe_session_id=session_id,
                        stripe_customer_id=sess.get("customer"),
                        stripe_subscription_id=sess.get("subscription"),
                        plan=plan,
                    )
                    if not _is_test_or_bot(request):
                        store.record_funnel_event("checkout_completed", f"/checkout/success/{plan}")
                else:
                    error_msg = "Payment is still processing. Reload this page in a few seconds."
            except Exception as exc:
                error_msg = str(exc)
        else:
            error_msg = "Missing Stripe Checkout session ID."

        ctx = _base_ctx(
            request,
            title="Subscription Active | ChargeGate",
            description="Your ChargeGate flat-rate subscription is active. Copy your API key and connect Stripe or Shopify webhooks.",
            path="/checkout/success",
        )
        ctx.update({"issued_key": issued_key, "record": record, "error_msg": error_msg})
        return TEMPLATES.TemplateResponse(request, "checkout_success.html", ctx)

    @app.get("/checkout/cancel", response_class=HTMLResponse)
    async def checkout_cancel(request: Request):
        ctx = _base_ctx(
            request,
            title="Checkout Canceled | ChargeGate",
            description="No charge was made. Continue using the free ChargeGate pre-checker or return to pricing anytime.",
            path="/checkout/cancel",
        )
        return TEMPLATES.TemplateResponse(request, "checkout_cancel.html", ctx)

    # --- Core API Endpoints ---

    @app.post("/api/check")
    async def api_check(
        payload: CheckRequest,
        request: Request,
        response: Response,
        x_api_key: str | None = Header(default=None),
    ):
        pro_account = store.verify_api_key(x_api_key or "")
        client_key, new_cookie = _client_key(request)

        if payload.pod_image_data_url:
            ok_img, img_err = validate_pod_image_data_url(
                payload.pod_image_data_url,
                max_bytes=settings.max_image_bytes,
                max_pixels=settings.max_image_pixels,
            )
            if not ok_img:
                raise HTTPException(status_code=400, detail=img_err)

        quota_info: dict[str, Any]
        if pro_account:
            quota_info = {
                "tier": pro_account["plan"],
                "remaining_free": None,
                "limit": pro_account["monthly_limit"],
            }
        else:
            allowed, used, remaining = store.check_and_consume_free_quota(
                client_key, settings.free_daily_limit
            )
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "free_limit_reached",
                        "message": (
                            f"You have used all {settings.free_daily_limit} free pre-checks for today. "
                            "Upgrade to ChargeGate Starter (€59/month flat, 0% commission) for up to 200 disputes/month."
                        ),
                        "free_used": used,
                        "free_limit": settings.free_daily_limit,
                        "upgrade_url": "/pricing",
                    },
                )
            quota_info = {
                "tier": "free",
                "free_used": used,
                "free_remaining": remaining,
                "free_limit": settings.free_daily_limit,
            }

        inp = DisputeInput(
            platform=payload.platform,
            reason_code=payload.reason_code,
            currency=payload.currency,
            amount=payload.amount,
            dispute_fee=payload.dispute_fee,
            counter_fee=payload.counter_fee,
            ops_cost=payload.ops_cost,
            days_to_deadline=payload.days_to_deadline,
            avs_match=payload.avs_match,
            cvv_match=payload.cvv_match,
            three_ds_authenticated=payload.three_ds_authenticated,
            tracking_delivered=payload.tracking_delivered,
            address_match=payload.address_match,
            policy_disclosed=payload.policy_disclosed,
            ce3_prior_tx_count=payload.ce3_prior_tx_count,
            ce3_matching_elements=payload.ce3_matching_elements,
            support_chat=payload.support_chat,
            usage_and_tracking=payload.usage_and_tracking,
            has_pod_image=bool(payload.pod_image_data_url),
        )

        rules = evaluate_deterministic_rules(inp)
        ai_result = await evaluate_with_reax(
            settings, inp, rules, pod_image_data_url=payload.pod_image_data_url
        )
        decision = compute_final_decision(inp, rules, ai_result)
        decision["quota"] = quota_info

        if not _is_test_or_bot(request):
            store.record_funnel_event("check_run", payload.reason_code)

        if new_cookie:
            response.set_cookie(
                "cg_anon",
                new_cookie,
                max_age=86400 * 30,
                httponly=True,
                secure=settings.app_base_url.startswith("https://"),
                samesite="lax",
            )
        return decision

    @app.post("/api/webhooks/dispute")
    async def api_dispute_webhook(
        request: Request,
        x_api_key: str | None = Header(default=None),
    ):
        """Authenticated Stripe/Shopify dispute webhook receiver returning EV gate verdict JSON."""
        pro_account = store.verify_api_key(x_api_key or "")
        if not pro_account:
            raise HTTPException(
                status_code=401,
                detail="Valid X-API-Key required (issued automatically after Stripe Checkout on Starter or Agency plans).",
            )
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.")

        # Support both Stripe charge.dispute.created envelope and flat ChargeGate JSON
        dispute_obj = body.get("data", {}).get("object") if isinstance(body.get("data"), dict) else body
        if not isinstance(dispute_obj, dict):
            raise HTTPException(status_code=400, detail="Expected dispute object.")

        reason_raw = str(dispute_obj.get("reason") or dispute_obj.get("reason_code") or "fraudulent").lower()
        reason_map: dict[str, ReasonCode] = {
            "fraudulent": "fraudulent",
            "product_not_received": "product_not_received",
            "product_unacceptable": "product_unacceptable",
            "product_not_as_described": "product_unacceptable",
            "subscription_canceled": "subscription_canceled",
            "credit_not_processed": "credit_not_processed",
            "duplicate": "duplicate",
        }
        reason_code: ReasonCode = reason_map.get(reason_raw, "fraudulent")

        amount_raw = dispute_obj.get("amount", 100)
        # Stripe sends minor currency units (cents) as integers >= 100 when event type starts with charge.dispute
        is_stripe_event = str(body.get("type", "")).startswith("charge.dispute")
        amount = float(amount_raw) / 100.0 if is_stripe_event and isinstance(amount_raw, int) else float(amount_raw)
        currency = str(dispute_obj.get("currency", "EUR")).upper()
        if currency not in {"EUR", "USD", "GBP"}:
            currency = "EUR"

        ev = dispute_obj.get("evidence") if isinstance(dispute_obj.get("evidence"), dict) else {}
        inp = DisputeInput(
            platform="stripe" if is_stripe_event else str(dispute_obj.get("platform", "stripe")).lower() if str(dispute_obj.get("platform", "stripe")).lower() in {"stripe", "shopify"} else "stripe",
            reason_code=reason_code,
            currency=currency,
            amount=max(1.0, amount),
            days_to_deadline=int(dispute_obj.get("days_to_deadline", 10)),
            tracking_delivered=bool(ev.get("shipping_tracking_number") or dispute_obj.get("tracking_delivered")),
            address_match=bool(ev.get("shipping_address") or dispute_obj.get("address_match")),
            policy_disclosed=bool(ev.get("refund_policy_disclosure") or ev.get("cancellation_policy_disclosure") or dispute_obj.get("policy_disclosed")),
            avs_match=bool(dispute_obj.get("avs_match", False)),
            cvv_match=bool(dispute_obj.get("cvv_match", False)),
            support_chat=str(ev.get("customer_communication") or dispute_obj.get("support_chat") or "")[:5500],
            usage_and_tracking=str(ev.get("access_activity_log") or ev.get("uncategorized_text") or dispute_obj.get("usage_and_tracking") or "")[:5500],
        )
        rules = evaluate_deterministic_rules(inp)
        ai_result = await evaluate_with_reax(settings, inp, rules)
        decision = compute_final_decision(inp, rules, ai_result)
        return {
            "dispute_id": dispute_obj.get("id"),
            "plan": pro_account["plan"],
            "human_review_required": True,
            **decision,
        }

    @app.post("/api/checkout")
    async def api_checkout(payload: CheckoutRequest, request: Request):
        if not _is_test_or_bot(request):
            store.record_funnel_event("checkout_started", payload.plan)
        try:
            session = await create_checkout_session(settings, payload.plan)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        return {"checkout_url": session["url"], "session_id": session["id"]}

    @app.get("/checkout/start/{plan}")
    async def checkout_start_redirect(plan: Literal["starter", "agency"], request: Request):
        if not _is_test_or_bot(request):
            store.record_funnel_event("checkout_started", plan)
        try:
            session = await create_checkout_session(settings, plan)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        return RedirectResponse(url=session["url"], status_code=303)

    @app.post("/api/billing-portal")
    async def api_billing_portal(x_api_key: str | None = Header(default=None)):
        pro_account = store.verify_api_key(x_api_key or "")
        if not pro_account or not pro_account.get("stripe_customer_id"):
            raise HTTPException(status_code=401, detail="Valid ChargeGate API key required.")
        try:
            portal = await create_billing_portal_session(settings, pro_account["stripe_customer_id"])
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        return {"portal_url": portal["url"]}

    @app.post("/api/webhooks/stripe")
    async def api_stripe_webhook(request: Request, stripe_signature: str | None = Header(default=None)):
        raw = await request.body()
        if settings.stripe_webhook_secret:
            if not verify_stripe_webhook_signature(raw, stripe_signature or "", settings.stripe_webhook_secret):
                raise HTTPException(status_code=400, detail="Invalid Stripe signature.")
        try:
            event = json.loads(raw.decode("utf-8"))
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON.")
        etype = event.get("type", "")
        obj = (event.get("data") or {}).get("object") or {}
        if etype == "customer.subscription.deleted":
            store.deactivate_subscription(str(obj.get("id") or ""))
        return {"received": True, "type": etype}

    @app.post("/api/track")
    async def api_track(payload: TrackRequest, request: Request):
        if not _is_test_or_bot(request):
            store.record_funnel_event(payload.event, payload.page)
        return {"ok": True}

    return app


app = create_app()
