"""Application configuration loaded dynamically from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_name: str
    app_base_url: str
    dm_api_url: str
    dm_api_key: str
    dm_model: str
    dm_timeout_seconds: float
    stripe_secret_key: str
    stripe_publishable_key: str
    stripe_price_starter: str
    stripe_price_agency: str
    stripe_portal_config_id: str
    stripe_webhook_secret: str
    session_secret: str
    database_url: str
    data_dir: str
    free_daily_limit: int
    free_sample_daily_limit: int
    max_image_bytes: int
    max_image_pixels: int
    contact_email: str


# Older public address: pages redirect (301); API, webhooks, running checkouts and files are served there directly.
LEGACY_HOSTS = frozenset({"chargegate.app.mintapis.com"})
LEGACY_DIRECT_PREFIXES = ("/api/", "/checkout/", "/static/", "/healthz")
INDEXNOW_KEY = "734625d4225ff065f9528bca681d870c"  # public by design (indexnow.org)


def get_settings() -> Settings:
    return Settings(
        app_name="ChargeGate",
        app_base_url=os.getenv("APP_BASE_URL", "https://chargegate.decisionmodels.io").rstrip("/"),
        dm_api_url=os.getenv("DM_API_URL", "https://api.decisionmodels.io").rstrip("/"),
        dm_api_key=os.getenv("DM_API_KEY", "").strip(),
        dm_model=os.getenv("DM_MODEL", "reax-1.5").strip() or "reax-1.5",
        dm_timeout_seconds=float(os.getenv("DM_TIMEOUT_SECONDS", "40")),
        stripe_secret_key=os.getenv("STRIPE_SECRET_KEY", "").strip(),
        stripe_publishable_key=os.getenv("STRIPE_PUBLISHABLE_KEY", "").strip(),
        stripe_price_starter=os.getenv("STRIPE_PRICE_STARTER", "").strip(),
        stripe_price_agency=os.getenv("STRIPE_PRICE_AGENCY", "").strip(),
        stripe_portal_config_id=os.getenv("STRIPE_PORTAL_CONFIG_ID", "").strip(),
        stripe_webhook_secret=os.getenv("STRIPE_WEBHOOK_SECRET", "").strip(),
        session_secret=os.getenv("SESSION_SECRET", "").strip() or "cg-ephemeral-dev-only",
        database_url=os.getenv("DATABASE_URL", "").strip(),
        data_dir=os.getenv("DATA_DIR", "/data"),
        free_daily_limit=int(os.getenv("FREE_DAILY_LIMIT", "3")),
        free_sample_daily_limit=int(os.getenv("FREE_SAMPLE_DAILY_LIMIT", "3")),
        max_image_bytes=4 * 1024 * 1024,
        max_image_pixels=2_000_000,
        contact_email=os.getenv("CONTACT_EMAIL", "info@decisionmodels.io"),
    )
