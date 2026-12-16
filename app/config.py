"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


def _get_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _get_list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    app_name: str
    app_version: str
    database_url: str
    ingest_key: str
    admin_key: str
    max_body_bytes: int
    max_events_per_batch: int
    rate_limit_requests: int
    rate_limit_window_seconds: int
    cors_origins: list[str]
    log_level: str
    retention_days: int = 30
    retention_cleanup_interval_seconds: int = 3600


def load_settings() -> Settings:
    return Settings(
        app_name=os.getenv("DRNET_APP_NAME", "Dr. Net Analytics API"),
        app_version=os.getenv("DRNET_API_VERSION", "1.0.0"),
        database_url=os.getenv("DATABASE_URL", "sqlite:///./data/drnet_analytics.db"),
        ingest_key=os.getenv("DRNET_INGEST_KEY", "").strip(),
        admin_key=os.getenv("DRNET_ADMIN_KEY", "").strip(),
        max_body_bytes=_get_int("DRNET_MAX_BODY_BYTES", 65536),
        max_events_per_batch=_get_int("DRNET_MAX_EVENTS_PER_BATCH", 50),
        rate_limit_requests=_get_int("DRNET_RATE_LIMIT_REQUESTS", 60),
        rate_limit_window_seconds=_get_int("DRNET_RATE_LIMIT_WINDOW_SECONDS", 60),
        cors_origins=_get_list("DRNET_CORS_ORIGINS", ["https://drnet.dnskube.com"]),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        retention_days=_get_int("DRNET_RETENTION_DAYS", 30),
        retention_cleanup_interval_seconds=_get_int(
            "DRNET_RETENTION_CLEANUP_INTERVAL_SECONDS", 3600
        ),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
