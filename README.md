# ChargeGate — Chargeback Evidence Gate for Stripe & Shopify

Pre-check Stripe and Shopify dispute evidence before submission using deterministic card-network & Visa Compelling Evidence 3.0 (CE 3.0) rules combined with calibrated EU-TEE typed-decision inference (`reax-1.5` via [Decision Models](https://decisionmodels.io)).

- **Live URL:** https://chargegate.app.mintapis.com
- **Pricing:** 3 free checks/day (no signup) · Starter €59/month flat (0% commission, up to 200 disputes/mo) · Agency €149/month flat (up to 1,000 disputes/mo)
- **Privacy:** Zero retention of dispute evidence or Proof-of-Delivery photos; EU-tier attested TEE processing (`reax-1.5`); GDPR Art. 28 DPA included.

## Stack
- Python 3.12 · FastAPI · Jinja2 SSR · Vanilla CSS/JS · SQLite (anonymous rate-limit hashes, aggregate funnel counts, hashed Pro API keys only)
- Live `reax-1.5` EU-TEE adapter (`POST /v1/systemone` and `POST /v1/multimodal`)
- Live Stripe Checkout subscription billing + Customer Billing Portal + Stripe/Shopify dispute webhook endpoint (`POST /api/webhooks/dispute`)

## Environment Variables
- `APP_BASE_URL` (default `https://chargegate.app.mintapis.com`)
- `DM_API_KEY` (Decision Models EU-TEE API key for `reax-1.5`)
- `DM_MODEL` (default `reax-1.5`)
- `STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`
- `STRIPE_PRICE_STARTER`, `STRIPE_PRICE_AGENCY`
- `STRIPE_WEBHOOK_SECRET` (optional for Stripe subscription lifecycle webhooks)
- `SESSION_SECRET` (salts anonymous rate-limit & API-key hashes)
- `DATA_DIR` (default `/data`)
