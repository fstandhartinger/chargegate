"""Zero-retention persistence layer (Postgres in production, SQLite fallback in local/tests).

Strictly NEVER persists dispute text, customer emails, support chats, or POD images.
Stores only salted IP rate-limit hashes (auto-pruned after 48h), anonymous aggregate funnel counters,
hashed Pro API keys, and monthly API usage counts.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None


class Store:
    def __init__(self, data_dir: str, salt: str, database_url: str = "") -> None:
        self._lock = threading.Lock()
        self._salt = salt
        self._database_url = database_url.strip()
        self.backend = "sqlite"
        self.db_path = ""

        if self._database_url and psycopg is not None:
            self.backend = "postgres"
        else:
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

    def _pg_connect(self):
        return psycopg.connect(self._database_url, autocommit=True, row_factory=dict_row, connect_timeout=10)

    def _sqlite_connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        ddl_statements = [
            """
            CREATE TABLE IF NOT EXISTS rate_events (
                key_hash TEXT NOT NULL,
                ts BIGINT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_rate_key_ts ON rate_events(key_hash, ts)",
            """
            CREATE TABLE IF NOT EXISTS funnel_events (
                day TEXT NOT NULL,
                event TEXT NOT NULL,
                page TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, event, page)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                key_hash TEXT PRIMARY KEY,
                key_prefix TEXT NOT NULL,
                plan TEXT NOT NULL,
                stripe_customer_id TEXT,
                stripe_subscription_id TEXT,
                stripe_session_id TEXT UNIQUE,
                active INTEGER NOT NULL DEFAULT 1,
                monthly_limit INTEGER NOT NULL DEFAULT 200,
                created_at BIGINT NOT NULL,
                last_sub_check BIGINT NOT NULL DEFAULT 0
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS monthly_usage (
                key_hash TEXT NOT NULL,
                ym TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (key_hash, ym)
            )
            """,
        ]
        if self.backend == "postgres":
            with self._pg_connect() as conn:
                with conn.cursor() as cur:
                    for stmt in ddl_statements:
                        cur.execute(stmt)
        else:
            with self._lock, self._sqlite_connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                for stmt in ddl_statements:
                    conn.execute(stmt)

    def _hash(self, value: str) -> str:
        return hashlib.sha256(f"{self._salt}:{value}".encode("utf-8")).hexdigest()

    def get_free_quota_status(self, client_key: str, limit: int, window_seconds: int = 86400) -> tuple[int, int]:
        now = int(time.time())
        cutoff = now - window_seconds
        key_hash = self._hash(client_key)
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS c FROM rate_events WHERE key_hash = %s AND ts >= %s", (key_hash, cutoff))
                row = cur.fetchone()
                used = int(row["c"]) if row else 0
                return used, max(0, limit - used)
        with self._lock, self._sqlite_connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM rate_events WHERE key_hash = ? AND ts >= ?",
                (key_hash, cutoff),
            ).fetchone()
            used = int(row["c"]) if row else 0
            return used, max(0, limit - used)

    def consume_free_quota(self, client_key: str, limit: int, window_seconds: int = 86400) -> tuple[int, int]:
        """Record one completed check in the 24h rolling window and return (used_after, remaining)."""
        now = int(time.time())
        cutoff = now - window_seconds
        key_hash = self._hash(client_key)
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM rate_events WHERE ts < %s", (now - 172800,))
                cur.execute("INSERT INTO rate_events(key_hash, ts) VALUES (%s, %s)", (key_hash, now))
                cur.execute("SELECT COUNT(*) AS c FROM rate_events WHERE key_hash = %s AND ts >= %s", (key_hash, cutoff))
                row = cur.fetchone()
                used = int(row["c"]) if row else 1
                return used, max(0, limit - used)
        with self._lock, self._sqlite_connect() as conn:
            conn.execute("DELETE FROM rate_events WHERE ts < ?", (now - 172800,))
            conn.execute("INSERT INTO rate_events(key_hash, ts) VALUES (?, ?)", (key_hash, now))
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM rate_events WHERE key_hash = ? AND ts >= ?",
                (key_hash, cutoff),
            ).fetchone()
            used = int(row["c"]) if row else 1
            return used, max(0, limit - used)

    def record_funnel_event(self, event: str, page: str) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        clean_event = "".join(ch for ch in event[:40] if ch.isalnum() or ch in "_-")
        clean_page = page[:80] or "/"
        if not clean_event:
            return
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO funnel_events(day, event, page, count) VALUES (%s, %s, %s, 1)
                    ON CONFLICT(day, event, page) DO UPDATE SET count = funnel_events.count + 1
                    """,
                    (day, clean_event, clean_page),
                )
            return
        with self._lock, self._sqlite_connect() as conn:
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
        monthly_limit = 1000 if plan == "agency" else 200
        now = int(time.time())
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT key_prefix, plan, stripe_customer_id, stripe_subscription_id, active, monthly_limit FROM api_keys WHERE stripe_session_id = %s",
                    (stripe_session_id,),
                )
                existing = cur.fetchone()
                if existing:
                    return None, dict(existing)
                raw_key = f"cg_live_{secrets.token_urlsafe(24)}"
                key_hash = self._hash(raw_key)
                key_prefix = raw_key[:14]
                cur.execute(
                    """
                    INSERT INTO api_keys(key_hash, key_prefix, plan, stripe_customer_id, stripe_subscription_id, stripe_session_id, active, monthly_limit, created_at, last_sub_check)
                    VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s)
                    """,
                    (key_hash, key_prefix, plan, stripe_customer_id, stripe_subscription_id, stripe_session_id, monthly_limit, now, now),
                )
                return raw_key, {
                    "key_prefix": key_prefix,
                    "plan": plan,
                    "stripe_customer_id": stripe_customer_id,
                    "stripe_subscription_id": stripe_subscription_id,
                    "active": 1,
                    "monthly_limit": monthly_limit,
                }

        with self._lock, self._sqlite_connect() as conn:
            existing = conn.execute(
                "SELECT key_prefix, plan, stripe_customer_id, stripe_subscription_id, active, monthly_limit FROM api_keys WHERE stripe_session_id = ?",
                (stripe_session_id,),
            ).fetchone()
            if existing:
                return None, dict(existing)

            raw_key = f"cg_live_{secrets.token_urlsafe(24)}"
            key_hash = self._hash(raw_key)
            key_prefix = raw_key[:14]
            conn.execute(
                """
                INSERT INTO api_keys(key_hash, key_prefix, plan, stripe_customer_id, stripe_subscription_id, stripe_session_id, active, monthly_limit, created_at, last_sub_check)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (key_hash, key_prefix, plan, stripe_customer_id, stripe_subscription_id, stripe_session_id, monthly_limit, now, now),
            )
            return raw_key, {
                "key_prefix": key_prefix,
                "plan": plan,
                "stripe_customer_id": stripe_customer_id,
                "stripe_subscription_id": stripe_subscription_id,
                "active": 1,
                "monthly_limit": monthly_limit,
            }

    def lookup_api_key_any_status(self, raw_key: str) -> dict[str, Any] | None:
        """Look up a ChargeGate API key regardless of active flag (enables recovery & billing portal access)."""
        if not raw_key or not raw_key.startswith("cg_live_"):
            return None
        key_hash = self._hash(raw_key.strip())
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT key_hash, key_prefix, plan, stripe_customer_id, stripe_subscription_id, active, monthly_limit, last_sub_check FROM api_keys WHERE key_hash = %s",
                    (key_hash,),
                )
                row = cur.fetchone()
                return dict(row) if row else None
        with self._lock, self._sqlite_connect() as conn:
            row = conn.execute(
                "SELECT key_hash, key_prefix, plan, stripe_customer_id, stripe_subscription_id, active, monthly_limit, last_sub_check FROM api_keys WHERE key_hash = ?",
                (key_hash,),
            ).fetchone()
            return dict(row) if row else None

    def verify_api_key(self, raw_key: str) -> dict[str, Any] | None:
        acc = self.lookup_api_key_any_status(raw_key)
        if not acc or int(acc.get("active") or 0) != 1:
            return None
        return acc

    def get_monthly_usage(self, key_hash: str) -> int:
        ym = time.strftime("%Y-%m", time.gmtime())
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT count FROM monthly_usage WHERE key_hash = %s AND ym = %s", (key_hash, ym))
                row = cur.fetchone()
                return int(row["count"]) if row else 0
        with self._lock, self._sqlite_connect() as conn:
            row = conn.execute(
                "SELECT count FROM monthly_usage WHERE key_hash = ? AND ym = ?",
                (key_hash, ym),
            ).fetchone()
            return int(row["count"]) if row else 0

    def increment_monthly_usage(self, key_hash: str) -> int:
        ym = time.strftime("%Y-%m", time.gmtime())
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO monthly_usage(key_hash, ym, count) VALUES (%s, %s, 1)
                    ON CONFLICT(key_hash, ym) DO UPDATE SET count = monthly_usage.count + 1
                    RETURNING count
                    """,
                    (key_hash, ym),
                )
                row = cur.fetchone()
                return int(row["count"]) if row else 1
        with self._lock, self._sqlite_connect() as conn:
            conn.execute(
                """
                INSERT INTO monthly_usage(key_hash, ym, count) VALUES (?, ?, 1)
                ON CONFLICT(key_hash, ym) DO UPDATE SET count = count + 1
                """,
                (key_hash, ym),
            )
            row = conn.execute("SELECT count FROM monthly_usage WHERE key_hash = ? AND ym = ?", (key_hash, ym)).fetchone()
            return int(row["count"]) if row else 1

    def update_sub_check(
        self,
        key_hash: str,
        active: bool,
        plan: str | None = None,
        monthly_limit: int | None = None,
    ) -> None:
        now = int(time.time())
        act_int = 1 if active else 0
        if plan is not None and monthly_limit is not None:
            if self.backend == "postgres":
                with self._pg_connect() as conn, conn.cursor() as cur:
                    cur.execute(
                        "UPDATE api_keys SET active = %s, plan = %s, monthly_limit = %s, last_sub_check = %s WHERE key_hash = %s",
                        (act_int, plan, monthly_limit, now, key_hash),
                    )
                return
            with self._lock, self._sqlite_connect() as conn:
                conn.execute(
                    "UPDATE api_keys SET active = ?, plan = ?, monthly_limit = ?, last_sub_check = ? WHERE key_hash = ?",
                    (act_int, plan, monthly_limit, now, key_hash),
                )
            return
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE api_keys SET active = %s, last_sub_check = %s WHERE key_hash = %s",
                    (act_int, now, key_hash),
                )
            return
        with self._lock, self._sqlite_connect() as conn:
            conn.execute(
                "UPDATE api_keys SET active = ?, last_sub_check = ? WHERE key_hash = ?",
                (act_int, now, key_hash),
            )

    def deactivate_subscription(self, stripe_subscription_id: str) -> None:
        if not stripe_subscription_id:
            return
        if self.backend == "postgres":
            with self._pg_connect() as conn, conn.cursor() as cur:
                cur.execute("UPDATE api_keys SET active = 0 WHERE stripe_subscription_id = %s", (stripe_subscription_id,))
            return
        with self._lock, self._sqlite_connect() as conn:
            conn.execute(
                "UPDATE api_keys SET active = 0 WHERE stripe_subscription_id = ?",
                (stripe_subscription_id,),
            )
