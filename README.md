# ChargeGate — Chargeback Evidence Gate for Stripe & Shopify

Pre-check Stripe and Shopify dispute evidence before submission using deterministic card-network & Visa Compelling Evidence 3.0 (CE 3.0) rules combined with EU-tier typed-decision rubric scoring (`reax-1.5` via [Decision Models](https://decisionmodels.io)).

- **Live URL:** https://chargegate.app.mintapis.com
- **Pricing:** Free (3 custom checks/day + 3 built-in sample runs, no login) · Starter €59/month net flat (0% commission, up to 200 disputes/mo) · Agency €149/month net flat (up to 1,000 disputes/mo)
- **Privacy:** Zero cookies, zero retention of dispute evidence or Proof-of-Delivery photos; EU-tier `reax-1.5` TEE model; GDPR Art. 28 DPA covers free & paid B2B use.

## Stack
- Python 3.12 · FastAPI · Jinja2 SSR · Vanilla CSS/JS · PostgreSQL in production (SQLite fallback in local/tests)
- Live `reax-1.5` EU-tier adapter (`POST /v1/systemone` and `POST /v1/multimodal`)
- Live Stripe Checkout subscription billing + self-service Stripe Billing Portal (`/pricing#manage-billing`) + authenticated Backend REST API (`POST /api/v1/disputes/check`, legacy alias `/api/webhooks/dispute`)

## Environment Variables
- `APP_BASE_URL` (default `https://chargegate.app.mintapis.com`)
- `DATABASE_URL` (PostgreSQL connection URL for persistent API keys, monthly quotas, and aggregate funnel counts)
- `DM_API_KEY` (Decision Models EU-tier API key for `reax-1.5`)
- `DM_MODEL` (default `reax-1.5`)
- `STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`
- `STRIPE_PRICE_STARTER`, `STRIPE_PRICE_AGENCY`
- `STRIPE_WEBHOOK_SECRET` (optional; `/api/webhooks/stripe` fails closed with HTTP 503 if unset, while live subscription freshness is checked automatically against Stripe's API)
- `SESSION_SECRET` (salts anonymous rate-limit & API-key hashes)
