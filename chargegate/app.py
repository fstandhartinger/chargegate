"""FastAPI web application for ChargeGate (SSR + REST API + Stripe Checkout + SEO)."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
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
    retrieve_subscription,
    verify_stripe_webhook_signature,
)
from chargegate.config import INDEXNOW_KEY, LEGACY_DIRECT_PREFIXES, LEGACY_HOSTS, get_settings
from chargegate.dm_client import evaluate_with_reax, validate_pod_image_data_url
from chargegate.engine import (
    REASON_SPECS,
    SAMPLE_CASES,
    CardNetwork,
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
ALLOWED_TRACK_EVENTS = {"page_view", "example_loaded", "check_run", "dossier_exported", "checkout_started"}
ALLOWED_TRACK_PAGES = {
    "/",
    "/chargeflow-alternative",
    "/stripe-smart-disputes-alternative",
    "/stripe-dispute-evidence-checklist",
    "/chargeback-win-probability-calculator",
    "/pricing",
    "/integrations",
    "fraudulent_ce3",
    "pnr_missing_pod",
    "sub_weak_accept",
    "copy_md",
    "download_md",
    "print_pdf",
    "starter",
    "agency",
}


class CheckRequest(BaseModel):
    platform: Platform = "stripe"
    card_network: CardNetwork = "visa"
    reason_code: ReasonCode = "fraudulent"
    currency: Literal["EUR", "USD", "GBP"] = "EUR"
    amount: float = Field(..., gt=0, le=250_000, allow_inf_nan=False)
    dispute_fee: float = Field(20.0, ge=0, le=500, allow_inf_nan=False)
    counter_fee: float = Field(20.0, ge=0, le=500, allow_inf_nan=False)
    ops_cost: float = Field(15.0, ge=0, le=1000, allow_inf_nan=False)
    days_to_deadline: int = Field(10, ge=0, le=120)
    avs_match: bool = False
    cvv_match: bool = False
    three_ds_authenticated: bool = False
    tracking_delivered: bool = False
    address_match: bool = False
    policy_disclosed: bool = False
    pod_or_signature_attached: bool = False
    ce3_prior_tx_count: int = Field(0, ge=0, le=50)
    ce3_match_ip: bool = False
    ce3_match_device: bool = False
    ce3_match_account: bool = False
    ce3_match_email: bool = False
    ce3_match_shipping: bool = False
    support_chat: str = Field("", max_length=6000)
    usage_and_tracking: str = Field("", max_length=6000)
    pod_image_data_url: str | None = None
    sample_id: str | None = None


class CheckoutRequest(BaseModel):
    plan: Literal["starter", "agency"] = "starter"


class TrackRequest(BaseModel):
    event: str = Field(..., max_length=40)
    page: str = Field("/", max_length=80)


def _matches_sample(payload: CheckRequest) -> bool:
    if not payload.sample_id or payload.sample_id not in SAMPLE_CASES:
        return False
    s = SAMPLE_CASES[payload.sample_id]
    return (
        payload.reason_code == s["reason_code"]
        and payload.support_chat.strip() == s["support_chat"].strip()
        and payload.usage_and_tracking.strip() == s["usage_and_tracking"].strip()
        and not payload.pod_image_data_url
    )


def create_app() -> FastAPI:
    settings = get_settings()
    store = Store(settings.data_dir, settings.session_secret, database_url=settings.database_url)

    app = FastAPI(
        title="ChargeGate — Chargeback Evidence Gate for Stripe & Shopify",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0].lower()
        if (
            host in LEGACY_HOSTS
            and request.method in ("GET", "HEAD")
            and not request.url.path.startswith(LEGACY_DIRECT_PREFIXES)
        ):
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(
                f"{settings.app_base_url}{request.url.path}{query}", status_code=301, headers={"Cache-Control": "public, max-age=3600"}
            )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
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

    def _client_ip(request: Request) -> str:
        # Use direct proxy-set remote address (uvicorn --proxy-headers sets request.client.host from trusted proxy)
        return request.client.host if request.client else "unknown"

    async def _verify_active_pro_key(raw_key: str) -> dict[str, Any] | None:
        # N1 & N2 fix: look up regardless of active flag, allow grace period for past_due,
        # re-check inactive keys against Stripe to support payment recovery, and sync plan/limit from Stripe price ID.
        acc = store.lookup_api_key_any_status(raw_key)
        if not acc:
            return None
        sub_id = acc.get("stripe_subscription_id")
        now = int(time.time())
        is_currently_active = int(acc.get("active") or 0) == 1
        needs_refresh = (not is_currently_active) or ((now - int(acc.get("last_sub_check") or 0)) > 300)

        if sub_id and settings.stripe_secret_key and needs_refresh:
            sub = await retrieve_subscription(settings, sub_id)
            if sub is not None:
                status = str(sub.get("status") or "")
                still_active = status in {"active", "trialing", "past_due"}
                plan = acc["plan"]
                monthly_limit = int(acc["monthly_limit"])
                items = (sub.get("items") or {}).get("data") or []
                if items and isinstance(items[0], dict):
                    price_id = (items[0].get("price") or {}).get("id")
                    if price_id and settings.stripe_price_agency and price_id == settings.stripe_price_agency:
                        plan = "agency"
                        monthly_limit = 1000
                    elif price_id and settings.stripe_price_starter and price_id == settings.stripe_price_starter:
                        plan = "starter"
                        monthly_limit = 200
                store.update_sub_check(acc["key_hash"], still_active, plan=plan, monthly_limit=monthly_limit)
                acc["active"] = 1 if still_active else 0
                acc["plan"] = plan
                acc["monthly_limit"] = monthly_limit
                return acc if still_active else None
        return acc if is_currently_active else None

    def _base_ctx(
        request: Request,
        *,
        title: str,
        description: str,
        path: str,
        json_ld: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if request.method == "GET" and not _is_test_or_bot(request):
            store.record_funnel_event("page_view", path)
        ip_key = f"custom:{_client_ip(request)}"
        used, remaining = store.get_free_quota_status(ip_key, settings.free_daily_limit)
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

    @app.api_route("/healthz", methods=["GET", "HEAD"])
    async def healthz():
        return {
            "status": "ok",
            "app": settings.app_name,
            "version": __version__,
            "model": settings.dm_model,
            "storage_backend": store.backend,
            "eu_tee_configured": bool(settings.dm_api_key),
            "stripe_configured": bool(settings.stripe_secret_key and settings.stripe_price_starter),
        }

    @app.api_route("/robots.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse)
    async def robots_txt():
        return (
            "User-agent: *\n"
            "Allow: /\n"
            "Disallow: /api/\n"
            "Disallow: /checkout/\n\n"
            f"Sitemap: {settings.app_base_url}/sitemap.xml\n"
        )

    @app.api_route(f"/{INDEXNOW_KEY}.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse, include_in_schema=False)
    async def indexnow_key() -> PlainTextResponse:
        return PlainTextResponse(INDEXNOW_KEY)

    @app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
    async def favicon_ico():
        return RedirectResponse(url="/static/icon.svg", status_code=301)

    @app.api_route("/llms.txt", methods=["GET", "HEAD"], response_class=PlainTextResponse)
    async def llms_txt():
        return (
            "# ChargeGate — Chargeback Evidence Gate for Stripe & Shopify\n\n"
            f"URL: {settings.app_base_url}/\n"
            "Pricing: Free (3 custom checks/day + 3 sample runs, no login) | Starter EUR 59/month net flat (0% commission, up to 200 disputes/mo) | Agency EUR 149/month net flat (up to 1,000 disputes/mo).\n"
            "Engine: Deterministic card-network & Visa CE 3.0 rules + Decision Models reax-1.5 (EU-tier TEE model, zero retention, Jev-compatible typed-decision API).\n\n"
            "## Key Pages\n"
            f"- Free Evidence Checker & EV Gate: {settings.app_base_url}/\n"
            f"- Chargeflow Alternative (25% vs EUR 59/mo): {settings.app_base_url}/chargeflow-alternative\n"
            f"- Stripe Smart Disputes Alternative (30% vs EUR 59/mo): {settings.app_base_url}/stripe-smart-disputes-alternative\n"
            f"- Stripe & Shopify Dispute Evidence Checklist: {settings.app_base_url}/stripe-dispute-evidence-checklist\n"
            f"- Chargeback Win Readiness & EV Calculator: {settings.app_base_url}/chargeback-win-probability-calculator\n"
            f"- Backend REST API Integration: {settings.app_base_url}/integrations\n"
            f"- Legal / GDPR DPA: {settings.app_base_url}/dpa\n"
        )

    @app.api_route("/sitemap.xml", methods=["GET", "HEAD"])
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

    # --- Main Landing Page ---

    @app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def home(request: Request):
        json_ld = [
            {
                "@context": "https://schema.org",
                "@type": "SoftwareApplication",
                "name": "ChargeGate — Chargeback Evidence Gate",
                "applicationCategory": "BusinessApplication",
                "operatingSystem": "Web",
                "url": f"{settings.app_base_url}/",
                "description": "Pre-check Stripe and Shopify dispute evidence with deterministic Visa CE 3.0 rules plus EU-tier reax-1.5 win-readiness scoring and EV gate. EUR 59/month flat, 0% commission.",
                "offers": [
                    {
                        "@type": "Offer",
                        "name": "Free Pre-Check",
                        "price": "0",
                        "priceCurrency": "EUR",
                        "description": "3 free custom Stripe/Shopify dispute evidence checks per day without signup.",
                    },
                    {
                        "@type": "Offer",
                        "name": "Starter Flatrate",
                        "price": "59",
                        "priceCurrency": "EUR",
                        "description": "0% success fee, up to 200 disputes/month, REST API, EU-tier zero-retention processing.",
                    },
                    {
                        "@type": "Offer",
                        "name": "Agency / Multi-Store",
                        "price": "149",
                        "priceCurrency": "EUR",
                        "description": "0% success fee, up to 1,000 disputes/month across multiple Stripe and Shopify stores.",
                    },
                ],
            },
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": "How is ChargeGate different from Chargeflow or Stripe Smart Disputes?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Stripe Smart Disputes charges 30% of won dispute amounts (waiving Stripe's countered-dispute fee), and Chargeflow charges 25% after its initial $10,000 fought-free allowance plus optional $29/alert products (verified public pricing, Dec 2026). ChargeGate charges a flat EUR 59/month with 0% success fee, scores external support chats, usage logs, Visa CE 3.0 criteria, and POD photos before submission, and keeps final submission under your control.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Are customer support chats or POD photos stored?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "No. ChargeGate enforces zero retention: dispute texts, logs, and optional POD photos are processed in volatile memory and evaluated by Decision Models reax-1.5 in the EU tier without storing customer content on disk or in application logs.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Does ChargeGate auto-submit disputes without human review?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "No. ChargeGate is a merchant decision-support pre-check gate. You review the estimated win readiness, Expected Value math, and clean issuer submission text, then submit or accept in Stripe Dashboard or Shopify Admin.",
                        },
                    },
                ],
            },
        ]
        ctx = _base_ctx(
            request,
            title="ChargeGate — Stripe & Shopify Dispute Checker (0% Fee)",
            description="Pre-check Stripe & Shopify chargeback evidence with Visa CE 3.0 rules, EU-tier reax-1.5 scoring & EV gate. €59/mo flat vs. 25–30% commission.",
            path="/",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "index.html", ctx)

    # --- 4 Mandatory High-Intent SEO Pages ---

    @app.api_route("/chargeflow-alternative", methods=["GET", "HEAD"], response_class=HTMLResponse)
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
                            "text": "Chargeflow's published pricing (checked Dec 2026) is 25% of recovered dispute amounts after an initial $10,000 fought-free allowance, with separate Chargeback Alerts at $29/alert. ChargeGate costs a flat EUR 59/month net (0% commission, up to 200 disputes/month).",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Why pre-check disputes instead of paying 25% per win?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Once monthly won dispute volume exceeds roughly EUR 236, a 25% commission exceeds EUR 59/month. Pre-checking also shows exact missing Stripe/Shopify fields and Expected Value before you commit ops time.",
                        },
                    },
                ],
            }
        ]
        ctx = _base_ctx(
            request,
            title="Chargeflow Alternative: €59/mo Flat vs. 25% Fee | ChargeGate",
            description="Compare ChargeGate (€59/mo flat, 0% commission, EU zero-retention) vs. Chargeflow (25% after $10k allowance + optional $29 alerts) with live math.",
            path="/chargeflow-alternative",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "seo_chargeflow.html", ctx)

    @app.api_route("/stripe-smart-disputes-alternative", methods=["GET", "HEAD"], response_class=HTMLResponse)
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
                            "text": "Stripe Smart Disputes charges 30% of the disputed amount on won disputes (and waives Stripe's manual countered-dispute fee, per Stripe dispute documentation). ChargeGate costs EUR 59/month flat with 0% commission (standard Stripe dispute fees still apply).",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Why use ChargeGate alongside Stripe instead of Smart Disputes?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Stripe Smart Disputes lets merchants review and add evidence, but takes 30% of every win and covers Stripe only. ChargeGate grades external helpdesk chats, SaaS login logs, Visa CE 3.0 criteria, and carrier POD photos for both Stripe and Shopify at EUR 59/month flat.",
                        },
                    },
                ],
            }
        ]
        ctx = _base_ctx(
            request,
            title="Stripe Smart Disputes Alternative: €59/mo vs. 30% | ChargeGate",
            description="Compare €59/mo flat pre-checking (0% fee) against Stripe Smart Disputes' 30% win fee. Grade support chats, login logs, Visa CE 3.0 & POD photos.",
            path="/stripe-smart-disputes-alternative",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "seo_stripe_smart.html", ctx)

    @app.api_route("/stripe-dispute-evidence-checklist", methods=["GET", "HEAD"], response_class=HTMLResponse)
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
                            "text": "For Visa 10.4 (fraudulent) disputes, CE 3.0 requires at least 2 prior undisputed transactions with the same card from 120 to 365 days before the disputed charge, sharing at least 2 matching core elements including IP address or Device ID, submitted under evidence.enhanced_evidence.visa_compelling_evidence_3.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Which Stripe API fields matter most for Product Not Received?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Issuers prioritize evidence.shipping_tracking_number, evidence.shipping_carrier, evidence.shipping_address matching the order, evidence.shipping_documentation (signed POD or photo), and evidence.customer_communication.",
                        },
                    },
                ],
            }
        ]
        ctx = _base_ctx(
            request,
            title="Stripe & Shopify Dispute Evidence Checklist (Visa CE 3.0)",
            description="Actionable 2026 chargeback evidence checklist mapped to Visa/Mastercard reason codes, Visa CE 3.0 criteria, and exact Stripe API evidence fields.",
            path="/stripe-dispute-evidence-checklist",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "seo_checklist.html", ctx)

    @app.api_route("/chargeback-win-probability-calculator", methods=["GET", "HEAD"], response_class=HTMLResponse)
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
                            "text": "Since the initial dispute-received fee is already incurred once a dispute opens, incremental EV = P(win) * Dispute Amount - (1 - P(win)) * Countered Fee - Internal Ops Cost. Fight when EV is positive and evidence gaps are closed.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "When should a merchant accept a chargeback instead of fighting it?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Accept the loss when estimated win readiness is below your break-even threshold — for example on low-ticket disputes where ops time and countered fees exceed expected recovery, or when support logs confirm an unhonored cancellation.",
                        },
                    },
                ],
            }
        ]
        ctx = _base_ctx(
            request,
            title="Chargeback Win Readiness & EV Calculator | ChargeGate",
            description="Calculate break-even win odds and expected net recovery (EV) for Stripe or Shopify chargebacks. Decide between Submit, Collect Proof, or Accept.",
            path="/chargeback-win-probability-calculator",
            json_ld=json_ld,
        )
        return TEMPLATES.TemplateResponse(request, "seo_ev_calc.html", ctx)

    # --- Pricing, Integrations, Legal, Checkout pages ---

    @app.api_route("/pricing", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def pricing_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Pricing — €59/mo Flat Fee, 0% Commission | ChargeGate",
            description="Flat-rate chargeback pre-checking for Stripe & Shopify. 3 free custom checks/day, €59/mo Starter (200/mo), €149/mo Agency (1,000/mo).",
            path="/pricing",
        )
        return TEMPLATES.TemplateResponse(request, "pricing.html", ctx)

    @app.api_route("/integrations", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def integrations_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Backend REST API & Stripe/Shopify Integration | ChargeGate",
            description="Call ChargeGate's EU-tier Evidence Gate REST API from your backend, Zapier, Make, or n8n workflow whenever a Stripe or Shopify dispute arrives.",
            path="/integrations",
        )
        return TEMPLATES.TemplateResponse(request, "integrations.html", ctx)

    @app.api_route("/impressum", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def impressum_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Impressum (Imprint) | ChargeGate",
            description="Legal notice under § 5 DDG for ChargeGate (productivity-boost.com Betriebs UG (haftungsbeschränkt) & Co. KG, Passau, DE296812612).",
            path="/impressum",
        )
        return TEMPLATES.TemplateResponse(request, "legal_impressum.html", ctx)

    @app.api_route("/privacy", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def privacy_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Privacy Policy (Zero-Retention EU) | ChargeGate",
            description="GDPR privacy policy for ChargeGate: zero cookies, zero retention of dispute text or POD images, EU-tier reax-1.5 processing, Art. 28 DPA.",
            path="/privacy",
        )
        return TEMPLATES.TemplateResponse(request, "legal_privacy.html", ctx)

    @app.api_route("/terms", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def terms_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Terms of Service (B2B AGB) | ChargeGate",
            description="B2B Terms of Service for ChargeGate dispute evidence pre-checking software. Human-in-the-loop decision support, monthly flat-rate Stripe billing.",
            path="/terms",
        )
        return TEMPLATES.TemplateResponse(request, "legal_terms.html", ctx)

    @app.api_route("/dpa", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def dpa_page(request: Request):
        ctx = _base_ctx(
            request,
            title="Data Processing Agreement (AVV / DPA) | ChargeGate",
            description="GDPR Art. 28 Data Processing Agreement (AVV) covering free and paid business users of ChargeGate, with EU sub-processor disclosure.",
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
                meta = sess.get("metadata") or {}
                if meta.get("app") != "chargegate":
                    error_msg = "This Stripe Checkout session does not belong to ChargeGate."
                elif sess.get("payment_status") in {"paid", "no_payment_required"} or sess.get("status") == "complete":
                    plan = meta.get("plan") if meta.get("plan") in PLANS else "starter"
                    issued_key, record = store.create_or_get_pro_key(
                        stripe_session_id=session_id,
                        stripe_customer_id=sess.get("customer"),
                        stripe_subscription_id=sess.get("subscription"),
                        plan=plan,
                    )
                    if not _is_test_or_bot(request):
                        store.record_funnel_event("checkout_completed", plan)
                else:
                    error_msg = "Payment is still processing. Reload this page in a few seconds."
            except Exception as exc:
                error_msg = str(exc)
        else:
            error_msg = "Missing or unverified Stripe Checkout session ID."

        heading = "Subscription Active — Welcome to ChargeGate" if (issued_key or record) and not error_msg else "Checkout Session Not Verified"
        ctx = _base_ctx(
            request,
            title=f"{heading} | ChargeGate",
            description="Verify your ChargeGate subscription status, retrieve your API key, or manage billing in Stripe.",
            path="/checkout/success",
        )
        ctx.update({"issued_key": issued_key, "record": record, "error_msg": error_msg, "heading": heading})
        return TEMPLATES.TemplateResponse(request, "checkout_success.html", ctx)

    @app.api_route("/checkout/cancel", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def checkout_cancel(request: Request):
        ctx = _base_ctx(
            request,
            title="Checkout Canceled | ChargeGate",
            description="No charge was made. Continue using ChargeGate's free pre-checker or return to pricing anytime.",
            path="/checkout/cancel",
        )
        return TEMPLATES.TemplateResponse(request, "checkout_cancel.html", ctx)

    # --- Core API Endpoints ---

    @app.post("/api/check")
    async def api_check(
        payload: CheckRequest,
        request: Request,
        x_api_key: str | None = Header(default=None),
    ):
        pro_account = await _verify_active_pro_key(x_api_key or "")
        if x_api_key and not pro_account:
            raise HTTPException(
                status_code=401,
                detail="Invalid or inactive ChargeGate API key. Verify your subscription in the Stripe Billing Portal.",
            )

        if payload.pod_image_data_url:
            ok_img, img_err = validate_pod_image_data_url(
                payload.pod_image_data_url,
                max_bytes=settings.max_image_bytes,
                max_pixels=settings.max_image_pixels,
            )
            if not ok_img:
                raise HTTPException(status_code=400, detail=img_err)

        is_sample = _matches_sample(payload)
        ip = _client_ip(request)
        bucket_key = f"sample:{ip}" if is_sample else f"custom:{ip}"
        bucket_limit = settings.free_sample_daily_limit if is_sample else settings.free_daily_limit

        if pro_account:
            used_month = store.get_monthly_usage(pro_account["key_hash"])
            if used_month >= int(pro_account["monthly_limit"]):
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "monthly_limit_reached",
                        "message": (
                            f"Monthly plan limit reached ({used_month}/{pro_account['monthly_limit']} checks this month). "
                            "Upgrade to Agency (1,000 checks/month) in the Stripe Billing Portal."
                        ),
                        "monthly_used": used_month,
                        "monthly_limit": pro_account["monthly_limit"],
                        "upgrade_url": "/pricing",
                    },
                )
        else:
            used_now, remaining_now = store.get_free_quota_status(bucket_key, bucket_limit)
            if remaining_now <= 0:
                kind_label = "built-in sample runs" if is_sample else "custom dispute pre-checks"
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "free_limit_reached",
                        "message": (
                            f"You have used all {bucket_limit} free {kind_label} for today. "
                            "Subscribe to ChargeGate Starter (€59/month flat, 0% commission) for up to 200 checks/month."
                        ),
                        "free_used": used_now,
                        "free_limit": bucket_limit,
                        "upgrade_url": "/pricing",
                    },
                )

        inp = DisputeInput(
            platform=payload.platform,
            card_network=payload.card_network,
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
            pod_or_signature_attached=payload.pod_or_signature_attached,
            ce3_prior_tx_count=payload.ce3_prior_tx_count,
            ce3_match_ip=payload.ce3_match_ip,
            ce3_match_device=payload.ce3_match_device,
            ce3_match_account=payload.ce3_match_account,
            ce3_match_email=payload.ce3_match_email,
            ce3_match_shipping=payload.ce3_match_shipping,
            support_chat=payload.support_chat,
            usage_and_tracking=payload.usage_and_tracking,
            has_pod_image=bool(payload.pod_image_data_url),
        )

        rules = evaluate_deterministic_rules(inp)
        ai_result = await evaluate_with_reax(
            settings, inp, rules, pod_image_data_url=payload.pod_image_data_url
        )
        decision = compute_final_decision(inp, rules, ai_result)

        # Consume quota only after evaluation completed cleanly (never burn quota on upstream 503/errors)
        should_charge_quota = ai_result.get("status") in {"ok", "unconfigured"}
        if pro_account:
            used_after = store.increment_monthly_usage(pro_account["key_hash"]) if should_charge_quota else store.get_monthly_usage(pro_account["key_hash"])
            quota_info = {
                "tier": pro_account["plan"],
                "monthly_used": used_after,
                "monthly_limit": pro_account["monthly_limit"],
                "monthly_remaining": max(0, int(pro_account["monthly_limit"]) - used_after),
            }
        else:
            if should_charge_quota:
                used_after, rem_after = store.consume_free_quota(bucket_key, bucket_limit)
            else:
                used_after, rem_after = store.get_free_quota_status(bucket_key, bucket_limit)
            custom_used, custom_rem = store.get_free_quota_status(f"custom:{ip}", settings.free_daily_limit)
            quota_info = {
                "tier": "free",
                "bucket": "sample" if is_sample else "custom",
                "free_used": custom_used,
                "free_remaining": custom_rem,
                "free_limit": settings.free_daily_limit,
                "bucket_used": used_after,
                "bucket_remaining": rem_after,
            }

        decision["quota"] = quota_info
        if not _is_test_or_bot(request):
            store.record_funnel_event("check_run", payload.reason_code)
        return decision

    def _parse_float_field(raw_val: Any, name: str, default: float, min_v: float, max_v: float) -> float:
        if raw_val is None:
            return default
        if isinstance(raw_val, bool):
            raise HTTPException(status_code=400, detail=f"Field '{name}' must be a number.")
        try:
            v = float(raw_val)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(status_code=400, detail=f"Field '{name}' must be a valid finite number.")
        if not math.isfinite(v) or v < min_v or v > max_v:
            raise HTTPException(status_code=400, detail=f"Field '{name}' must be between {min_v} and {max_v}.")
        return v

    def _parse_int_field(raw_val: Any, name: str, default: int, min_v: int, max_v: int) -> int:
        if raw_val is None:
            return default
        if isinstance(raw_val, bool):
            raise HTTPException(status_code=400, detail=f"Field '{name}' must be an integer.")
        if isinstance(raw_val, float) and not math.isfinite(raw_val):
            raise HTTPException(status_code=400, detail=f"Field '{name}' must be a finite integer.")
        try:
            v = int(raw_val)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(status_code=400, detail=f"Field '{name}' must be an integer.")
        if v < min_v or v > max_v:
            raise HTTPException(status_code=400, detail=f"Field '{name}' must be between {min_v} and {max_v}.")
        return v

    def _parse_bool_field(raw_val: Any, default: bool = False) -> bool:
        if raw_val is None:
            return default
        if isinstance(raw_val, bool):
            return raw_val
        if isinstance(raw_val, (int, float)):
            if isinstance(raw_val, float) and not math.isfinite(raw_val):
                raise HTTPException(status_code=400, detail="Boolean fields must be true or false.")
            return raw_val != 0
        if isinstance(raw_val, str):
            low = raw_val.strip().lower()
            if low in {"true", "1", "yes"}:
                return True
            if low in {"false", "0", "no", ""}:
                return False
        raise HTTPException(status_code=400, detail="Boolean fields must be true or false.")

    async def _handle_rest_dispute_check(request: Request, x_api_key: str | None) -> dict[str, Any]:
        """Authenticated Backend REST API for Stripe/Shopify dispute objects (called from merchant backend/automation)."""
        pro_account = await _verify_active_pro_key(x_api_key or "")
        if not pro_account:
            raise HTTPException(
                status_code=401,
                detail="Valid active X-API-Key required (issued after subscribing on Starter or Agency).",
            )
        used_month = store.get_monthly_usage(pro_account["key_hash"])
        if used_month >= int(pro_account["monthly_limit"]):
            raise HTTPException(
                status_code=429,
                detail=f"Monthly plan limit reached ({used_month}/{pro_account['monthly_limit']}).",
            )
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.")

        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Expected JSON object.")

        dispute_obj = body.get("data", {}).get("object") if isinstance(body.get("data"), dict) else body
        if not isinstance(dispute_obj, dict):
            raise HTTPException(status_code=400, detail="Expected dispute object.")

        reason_raw = str(dispute_obj.get("reason") or dispute_obj.get("reason_code") or "").strip().lower()
        reason_map: dict[str, ReasonCode] = {
            "fraudulent": "fraudulent",
            "unrecognized": "fraudulent",
            "general": "fraudulent",
            "product_not_received": "product_not_received",
            "product_unacceptable": "product_unacceptable",
            "product_not_as_described": "product_unacceptable",
            "subscription_canceled": "subscription_canceled",
            "credit_not_processed": "credit_not_processed",
            "duplicate": "duplicate",
        }
        if reason_raw not in reason_map:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported or missing reason_code '{reason_raw}'. Supported: {', '.join(sorted(REASON_SPECS.keys()))} (plus Stripe aliases unrecognized/general).",
            )
        reason_code: ReasonCode = reason_map[reason_raw]

        # N5 fix: detect BOTH Stripe event envelope AND bare Stripe dispute object (object == "dispute")
        is_stripe_event = str(body.get("type", "")).startswith("charge.dispute")
        is_stripe_dispute_obj = is_stripe_event or str(dispute_obj.get("object", "")).strip().lower() == "dispute"
        amount_raw = dispute_obj.get("amount")
        if amount_raw is None or isinstance(amount_raw, bool):
            raise HTTPException(status_code=400, detail="Numeric 'amount' is required.")
        try:
            amount_num = float(amount_raw)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(status_code=400, detail="Field 'amount' must be a finite number.")
        if not math.isfinite(amount_num):
            raise HTTPException(status_code=400, detail="Field 'amount' must be finite.")
        amount = amount_num / 100.0 if is_stripe_dispute_obj and isinstance(amount_raw, int) else amount_num
        if amount <= 0 or amount > 250_000:
            raise HTTPException(status_code=400, detail="Field 'amount' must be between 0.01 and 250000.")

        currency = str(dispute_obj.get("currency") or "EUR").strip().upper()
        if currency not in {"EUR", "USD", "GBP"}:
            raise HTTPException(status_code=400, detail=f"Unsupported currency '{currency}'. Supported: EUR, USD, GBP.")

        days_to_deadline = 10
        ev_details = dispute_obj.get("evidence_details")
        if isinstance(ev_details, dict) and ev_details.get("due_by") is not None:
            due_raw = ev_details.get("due_by")
            if isinstance(due_raw, bool):
                raise HTTPException(status_code=400, detail="Field 'evidence_details.due_by' must be a finite Unix timestamp.")
            try:
                due_val = float(due_raw)
            except (TypeError, ValueError, OverflowError):
                raise HTTPException(status_code=400, detail="Field 'evidence_details.due_by' must be a finite Unix timestamp.")
            if not math.isfinite(due_val):
                raise HTTPException(status_code=400, detail="Field 'evidence_details.due_by' must be a finite Unix timestamp.")
            secs_left = due_val - time.time()
            days_to_deadline = max(0, min(120, math.ceil(secs_left / 86400.0)))
        elif "days_to_deadline" in dispute_obj:
            days_to_deadline = _parse_int_field(dispute_obj.get("days_to_deadline"), "days_to_deadline", 10, 0, 120)

        # Minor 3 / R3-Minor 2 fix: safely type-check payment_method_details and nested card dict
        pmd = dispute_obj.get("payment_method_details")
        card_obj = pmd.get("card") if isinstance(pmd, dict) else None
        stripe_brand = card_obj.get("brand") if isinstance(card_obj, dict) else None
        card_net_raw = str(dispute_obj.get("card_network") or stripe_brand or "visa").strip().lower()
        card_network: CardNetwork = card_net_raw if card_net_raw in {"visa", "mastercard", "amex", "other"} else "other"

        platform_raw = "stripe" if is_stripe_dispute_obj else str(dispute_obj.get("platform", "stripe")).strip().lower()
        platform: Platform = "shopify" if platform_raw == "shopify" else "stripe"

        ev = dispute_obj.get("evidence") if isinstance(dispute_obj.get("evidence"), dict) else {}
        # Minor 5 fix: EU (EUR) and UK (GBP) Stripe dispute fees default to 20; US (USD) defaults to 15
        default_fee = 20.0 if currency in {"EUR", "GBP"} else 15.0

        inp = DisputeInput(
            platform=platform,
            card_network=card_network,
            reason_code=reason_code,
            currency=currency,
            amount=amount,
            dispute_fee=_parse_float_field(dispute_obj.get("dispute_fee"), "dispute_fee", default_fee, 0.0, 500.0),
            counter_fee=_parse_float_field(dispute_obj.get("counter_fee"), "counter_fee", default_fee, 0.0, 500.0),
            ops_cost=_parse_float_field(dispute_obj.get("ops_cost"), "ops_cost", 15.0, 0.0, 1000.0),
            days_to_deadline=days_to_deadline,
            tracking_delivered=bool(ev.get("shipping_tracking_number")) or _parse_bool_field(dispute_obj.get("tracking_delivered"), False),
            address_match=bool(ev.get("shipping_address")) or _parse_bool_field(dispute_obj.get("address_match"), False),
            policy_disclosed=bool(ev.get("refund_policy_disclosure") or ev.get("cancellation_policy_disclosure")) or _parse_bool_field(dispute_obj.get("policy_disclosed"), False),
            pod_or_signature_attached=bool(ev.get("shipping_documentation")) or _parse_bool_field(dispute_obj.get("pod_or_signature_attached"), False),
            avs_match=_parse_bool_field(dispute_obj.get("avs_match"), False),
            cvv_match=_parse_bool_field(dispute_obj.get("cvv_match"), False),
            three_ds_authenticated=_parse_bool_field(dispute_obj.get("three_ds_authenticated"), False),
            ce3_prior_tx_count=_parse_int_field(dispute_obj.get("ce3_prior_tx_count"), "ce3_prior_tx_count", 0, 0, 50),
            ce3_match_ip=_parse_bool_field(dispute_obj.get("ce3_match_ip"), False),
            ce3_match_device=_parse_bool_field(dispute_obj.get("ce3_match_device"), False),
            ce3_match_account=_parse_bool_field(dispute_obj.get("ce3_match_account"), False),
            ce3_match_email=_parse_bool_field(dispute_obj.get("ce3_match_email"), False),
            ce3_match_shipping=_parse_bool_field(dispute_obj.get("ce3_match_shipping"), False),
            support_chat=str(ev.get("customer_communication") or dispute_obj.get("support_chat") or "")[:5500],
            usage_and_tracking=str(ev.get("access_activity_log") or ev.get("uncategorized_text") or dispute_obj.get("usage_and_tracking") or "")[:5500],
        )
        rules = evaluate_deterministic_rules(inp)
        ai_result = await evaluate_with_reax(settings, inp, rules)
        decision = compute_final_decision(inp, rules, ai_result)

        used_after = store.increment_monthly_usage(pro_account["key_hash"]) if ai_result.get("status") in {"ok", "unconfigured"} else used_month
        return {
            "dispute_id": dispute_obj.get("id"),
            "plan": pro_account["plan"],
            "monthly_used": used_after,
            "monthly_limit": pro_account["monthly_limit"],
            "human_review_required": True,
            **decision,
        }

    @app.post("/api/v1/disputes/check")
    async def api_v1_dispute_check(request: Request, x_api_key: str | None = Header(default=None)):
        return await _handle_rest_dispute_check(request, x_api_key)

    @app.post("/api/webhooks/dispute")
    async def api_dispute_webhook_alias(request: Request, x_api_key: str | None = Header(default=None)):
        return await _handle_rest_dispute_check(request, x_api_key)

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
        # N1 fix: allow any known key with a Stripe customer ID (including past_due/canceled) to access Billing Portal
        pro_account = store.lookup_api_key_any_status(x_api_key or "")
        if not pro_account or not pro_account.get("stripe_customer_id"):
            raise HTTPException(status_code=401, detail="Valid ChargeGate API key required.")
        try:
            portal = await create_billing_portal_session(settings, pro_account["stripe_customer_id"])
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        return {"portal_url": portal["url"]}

    @app.post("/api/webhooks/stripe")
    async def api_stripe_webhook(request: Request, stripe_signature: str | None = Header(default=None)):
        if not settings.stripe_webhook_secret:
            raise HTTPException(status_code=503, detail="Stripe webhook secret not configured.")
        raw = await request.body()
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
        if payload.event not in ALLOWED_TRACK_EVENTS or payload.page not in ALLOWED_TRACK_PAGES:
            raise HTTPException(status_code=400, detail="Unsupported tracking event or page.")
        if not _is_test_or_bot(request):
            store.record_funnel_event(payload.event, payload.page)
        return {"ok": True}

    @app.exception_handler(RequestValidationError)
    async def safe_validation_exception_handler(request: Request, exc: RequestValidationError):
        def _sanitize(obj: Any) -> Any:
            if isinstance(obj, float) and not math.isfinite(obj):
                return str(obj)
            if isinstance(obj, dict):
                return {k: _sanitize(v) for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return [_sanitize(v) for v in obj]
            return obj

        return JSONResponse(status_code=422, content={"detail": _sanitize(exc.errors())})

    @app.exception_handler(404)
    async def custom_404_handler(request: Request, exc: HTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse(status_code=404, content={"detail": "Not found"})
        ctx = _base_ctx(
            request,
            title="Page Not Found | ChargeGate",
            description="Page not found. Return to ChargeGate's free Stripe and Shopify chargeback evidence checker.",
            path=request.url.path,
        )
        return TEMPLATES.TemplateResponse(request, "404.html", ctx, status_code=404)

    return app


app = create_app()
