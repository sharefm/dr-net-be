"""Pydantic v2 request and response schemas matching Dr. Net's AnalyticsService contract."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


# Defense-in-depth blocklist: never persist sensitive network/device identifiers even if sent.
BLOCKED_PROPERTY_KEYS = frozenset(
    {
        "ssid",
        "bssid",
        "ip",
        "ip_address",
        "local_ip",
        "gateway_ip",
        "dns_ip",
        "target_host",
        "hostname",
        "tower_id",
        "cell_id",
        "enodeb_id",
        "imei",
        "imsi",
        "iccid",
        "mac",
        "mac_address",
        "phone_number",
        "email",
        "latitude",
        "longitude",
    }
)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _sanitize_properties(raw: dict[str, Any]) -> dict[str, Any]:
    if len(raw) > 32:
        raise ValueError("properties may contain at most 32 keys")

    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        norm_key = str(key).strip()
        if not norm_key or len(norm_key) > 64:
            continue
        if norm_key.lower() in BLOCKED_PROPERTY_KEYS:
            continue
        if isinstance(value, (bool, int, float)) or value is None:
            cleaned[norm_key] = value
        elif isinstance(value, str):
            cleaned[norm_key] = value[:128]
        elif isinstance(value, list):
            cleaned[norm_key] = [
                item[:64] if isinstance(item, str) else item
                for item in value[:20]
                if isinstance(item, (str, int, float, bool))
            ]
    return cleaned


class EventItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    event_id: UUID
    name: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-z0-9_.-]+$")
    timestamp: datetime
    screen: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-z0-9_.-]+$")
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timestamp")
    @classmethod
    def ensure_utc_timestamp(cls, v: datetime) -> datetime:
        return _normalize_utc(v)

    @field_validator("properties")
    @classmethod
    def sanitize_props(cls, v: dict[str, Any]) -> dict[str, Any]:
        return _sanitize_properties(v)


class EventBatchRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    install_id: UUID
    session_id: UUID
    app_version: str = Field(..., min_length=1, max_length=32)
    platform: str = Field(..., min_length=1, max_length=24)
    os_version: str = Field(..., min_length=1, max_length=64)
    language: str = Field(..., min_length=2, max_length=16)
    sent_at: datetime
    events: list[EventItem] = Field(..., min_length=1, max_length=50)

    @field_validator("sent_at")
    @classmethod
    def ensure_utc_sent_at(cls, v: datetime) -> datetime:
        return _normalize_utc(v)

    @field_validator("platform", "language")
    @classmethod
    def normalize_lowercase(cls, v: str) -> str:
        return v.strip().lower()


class EventBatchResponse(BaseModel):
    status: str = "accepted"
    received: int
    inserted: int
    duplicates: int


class HealthResponse(BaseModel):
    status: str
    database: str
    version: str


class CountItem(BaseModel):
    key: str
    count: int


class SpeedtestSummary(BaseModel):
    completed_count: int
    avg_download_mbps: float | None = None
    avg_upload_mbps: float | None = None
    avg_ping_ms: float | None = None


class OverviewStatsResponse(BaseModel):
    days: int
    total_events: int
    unique_installs: int
    unique_sessions: int
    events_by_name: list[CountItem]
    tabs_viewed: list[CountItem]
    languages: list[CountItem]
    app_versions: list[CountItem]
    os_versions: list[CountItem]
    auto_test_issues: list[CountItem]
    speedtest: SpeedtestSummary


class DailyStatsPoint(BaseModel):
    date: str
    events: int
    unique_installs: int
    unique_sessions: int


class DailyStatsResponse(BaseModel):
    days: int
    series: list[DailyStatsPoint]


class StoredEventOut(BaseModel):
    event_id: str
    install_id: str
    session_id: str
    event_name: str
    screen: str
    app_version: str
    platform: str
    os_version: str
    language: str
    source_ip: str | None = None
    properties: dict[str, Any]
    client_ts: datetime
    received_at: datetime


ALLOWED_CONNECTION_TYPES = frozenset(
    {"wifi", "cellular", "ethernet", "vpn", "other", "unknown"}
)


class HeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    heartbeat_id: UUID | None = None
    install_id: UUID
    app_version: str = Field(..., min_length=1, max_length=32)
    platform: str = Field(..., min_length=1, max_length=24)
    os_version: str = Field(..., min_length=1, max_length=64)
    language: str = Field(default="en", min_length=2, max_length=16)
    connection_type: str = Field(default="unknown", min_length=1, max_length=24)
    sent_at: datetime | None = None

    @field_validator("sent_at")
    @classmethod
    def ensure_utc_sent_at(cls, v: datetime | None) -> datetime | None:
        return _normalize_utc(v) if v is not None else None

    @field_validator("platform", "language")
    @classmethod
    def normalize_lowercase(cls, v: str) -> str:
        return v.strip().lower()

    @field_validator("connection_type")
    @classmethod
    def validate_connection_type(cls, v: str) -> str:
        norm = v.strip().lower()
        if norm not in ALLOWED_CONNECTION_TYPES:
            raise ValueError(
                f"connection_type must be one of: {', '.join(sorted(ALLOWED_CONNECTION_TYPES))}"
            )
        return norm


class HeartbeatResponse(BaseModel):
    status: str = "ok"
    heartbeat_id: str
    duplicate: bool = False
    server_time: datetime


class StoredHeartbeatOut(BaseModel):
    heartbeat_id: str
    install_id: str
    app_version: str
    platform: str
    os_version: str
    language: str
    connection_type: str
    source_ip: str | None = None
    client_ts: datetime
    received_at: datetime


class HeartbeatSummaryResponse(BaseModel):
    days: int
    total_heartbeats: int
    unique_installs: int
    active_last_24h: int
    connection_types: list[CountItem]
    app_versions: list[CountItem]
    os_versions: list[CountItem]
    languages: list[CountItem]
