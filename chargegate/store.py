"""Minimal zero-retention SQLite store for anonymous rate limits, funnel counters, and Pro keys.

Strictly NEVER persists dispute text, customer emails, support chats, or POD images.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, data_dir: str, salt: str) -> None:
        self._lock = threading.Lock()
        self._salt = salt
        target_dir = Path(data_dir)
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            test_file = target_dir / ".writecheck"
            test_file.write_text("ok")
            test_file.unlink(missing_ok=True)
            db_path = target_dir / "chargegate.db"
        except OSError:
            fallback = Path("/tmp/chargegate-data")
            fallback.mkdir(parents=True, exist_ok=True)
            db_path = fallback / "chargegate.db"
        self.db_path = str(db_path)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS rate_events (
                    key_hash TEXT NOT NULL,
                    ts INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rate_key_ts ON rate_events(key_hash, ts);

                CREATE TABLE IF NOT EXISTS funnel_events (
                    day TEXT NOT NULL,
                    event TEXT NOT NULL,
                    page TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (day, event, page)
                );

                CREATE TABLE IF NOT EXISTS api_keys (
                    key_hash TEXT PRIMARY KEY,
                    key_prefix TEXT NOT NULL,
                    plan TEXT NOT NULL,
                    stripe_customer_id TEXT,
                    stripe_subscription_id TEXT,
                    stripe_session_id TEXT UNIQUE,
                    active INTEGER NOT NULL DEFAULT 1,
                    monthly_limit INTEGER NOT NULL DEFAULT 200,
                    created_at INTEGER NOT NULL
                );
                """
            )

    def _hash(self, value: str) -> str:
        return hashlib.sha256(f"{self._salt}:{value}".encode("utf-8")).hexdigest()

    def check_and_consume_free_quota(self, client_key: str, limit: int, window_seconds: int = 86400) -> tuple[bool, int, int]:
        """Return (allowed, used_after, remaining) within rolling 24h window."""
        now = int(time.time())
        cutoff = now - window_seconds
        key_hash = self._hash(client_key)
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM rate_events WHERE ts < ?", (now - 172800,))
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM rate_events WHERE key_hash = ? AND ts >= ?",
                (key_hash, cutoff),
            ).fetchone()
            used = int(row["c"]) if row else 0
            if used >= limit:
                return False, used, 0
            conn.execute("INSERT INTO rate_events(key_hash, ts) VALUES (?, ?)", (key_hash, now))
            used_after = used + 1
            return True, used_after, max(0, limit - used_after)

    def get_free_quota_status(self, client_key: str, limit: int, window_seconds: int = 86400) -> tuple[int, int]:
        now = int(time.time())
        cutoff = now - window_seconds
        key_hash = self._hash(client_key)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM rate_events WHERE key_hash = ? AND ts >= ?",
                (key_hash, cutoff),
            ).fetchone()
            used = int(row["c"]) if row else 0
            return used, max(0, limit - used)

    def record_funnel_event(self, event: str, page: str) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        clean_event = "".join(ch for ch in event[:40] if ch.isalnum() or ch in "_-")
        clean_page = page[:80] or "/"
        if not clean_event:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO funnel_events(day, event, page, count) VALUES (?, ?, ?, 1)
                ON CONFLICT(day, event, page) DO UPDATE SET count = count + 1
                """,
                (day, clean_event, clean_page),
            )

    def create_or_get_pro_key(
        self,
        *,
        stripe_session_id: str,
        stripe_customer_id: str | None,
        stripe_subscription_id: str | None,
        plan: str,
    ) -> tuple[str | None, dict[str, Any]]:
        """Idempotently issue a Pro API key for a verified Stripe Checkout Session.

        Returns (plaintext_key_once_or_none_if_already_issued, record).
        """
        monthly_limit = 1000 if plan == "agency" else 200
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT key_prefix, plan, stripe_customer_id, stripe_subscription_id, active, monthly_limit FROM api_keys WHERE stripe_session_id = ?",
                (stripe_session_id,),
            ).fetchone()
            if existing:
                return None, dict(existing)

            raw_key = f"cg_live_{secrets.token_urlsafe(24)}"
            key_hash = self._hash(raw_key)
            key_prefix = raw_key[:14]
            now = int(time.time())
            conn.execute(
                """
                INSERT INTO api_keys(key_hash, key_prefix, plan, stripe_customer_id, stripe_subscription_id, stripe_session_id, active, monthly_limit, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (key_hash, key_prefix, plan, stripe_customer_id, stripe_subscription_id, stripe_session_id, monthly_limit, now),
            )
            return raw_key, {
                "key_prefix": key_prefix,
                "plan": plan,
                "stripe_customer_id": stripe_customer_id,
                "stripe_subscription_id": stripe_subscription_id,
                "active": 1,
                "monthly_limit": monthly_limit,
            }

    def verify_api_key(self, raw_key: str) -> dict[str, Any] | None:
        if not raw_key or not raw_key.startswith("cg_live_"):
            return None
        key_hash = self._hash(raw_key.strip())
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT key_prefix, plan, stripe_customer_id, stripe_subscription_id, active, monthly_limit FROM api_keys WHERE key_hash = ? AND active = 1",
                (key_hash,),
            ).fetchone()
            return dict(row) if row else None

    def deactivate_subscription(self, stripe_subscription_id: str) -> None:
        if not stripe_subscription_id:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE api_keys SET active = 0 WHERE stripe_subscription_id = ?",
                (stripe_subscription_id,),
            )

    def get_funnel_summary(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT day, event, page, count FROM funnel_events ORDER BY day DESC, event ASC LIMIT 100"
            ).fetchall()
            return [dict(r) for r in rows]
