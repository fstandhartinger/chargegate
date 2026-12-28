"""Application configuration loaded exclusively from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_name: str = "ChargeGate"
    app_base_url: str = os.getenv("APP_BASE_URL", "https://chargegate.app.mintapis.com").rstrip("/")
    dm_api_url: str = os.getenv("DM_API_URL", "https://api.decisionmodels.io").rstrip("/")
    dm_api_key: str = os.getenv("DM_API_KEY", "").strip()
    dm_model: str = os.getenv("DM_MODEL", "reax-1.5").strip() or "reax-1.5"
    dm_timeout_seconds: float = float(os.getenv("DM_TIMEOUT_SECONDS", "40"))
    stripe_secret_key: str = os.getenv("STRIPE_SECRET_KEY", "").strip()
    stripe_publishable_key: str = os.getenv("STRIPE_PUBLISHABLE_KEY", "").strip()
    stripe_price_starter: str = os.getenv("STRIPE_PRICE_STARTER", "").strip()
    stripe_price_agency: str = os.getenv("STRIPE_PRICE_AGENCY", "").strip()
    stripe_webhook_secret: str = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
    session_secret: str = os.getenv("SESSION_SECRET", "").strip() or "cg-ephemeral-dev-only"
    data_dir: str = os.getenv("DATA_DIR", "/data")
    free_daily_limit: int = int(os.getenv("FREE_DAILY_LIMIT", "3"))
    max_image_bytes: int = 4 * 1024 * 1024
    max_image_pixels: int = 2_000_000
    contact_email: str = os.getenv("CONTACT_EMAIL", "info@decisionmodels.io")


def get_settings() -> Settings:
    return Settings()
