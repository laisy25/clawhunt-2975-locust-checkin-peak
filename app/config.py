"""Runtime configuration for the check-in service.

Every value comes from the environment: no DSN, credential or tenant id is
hard-coded.  Missing DATABASE_URL is a hard error with an actionable message
instead of a silent fallback to SQLite (a fallback would hide the real
PostgreSQL semantics this ticket is about: partial unique indexes).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    database_url: str
    db_pool_size: int
    db_max_overflow: int
    db_pool_timeout_seconds: float
    # Performance budget for the check-in endpoint, used by the report script.
    scan_latency_target_ms: int
    # How long a scan request may take before the API signals it as slow.
    slow_scan_ms: int
    app_env: str


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is not set. Example: "
            "postgresql+psycopg://checkin_app@127.0.0.1:5432/checkin"
        )
    return Settings(
        database_url=database_url,
        db_pool_size=_int_env("CHECKIN_DB_POOL_SIZE", 10),
        db_max_overflow=_int_env("CHECKIN_DB_MAX_OVERFLOW", 20),
        db_pool_timeout_seconds=_float_env("CHECKIN_DB_POOL_TIMEOUT_SECONDS", 5.0),
        scan_latency_target_ms=_int_env("CHECKIN_P95_TARGET_MS", 500),
        slow_scan_ms=_int_env("CHECKIN_SLOW_SCAN_MS", 300),
        app_env=os.environ.get("CHECKIN_APP_ENV", "local"),
    )


def reset_settings_cache() -> None:
    """Used by tests after they point DATABASE_URL at the test database."""
    get_settings.cache_clear()
