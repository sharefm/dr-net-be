"""End-to-end API tests for Dr. Net Analytics Backend."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_settings(
    tmp_path: Path,
    *,
    ingest_key: str = "",
    admin_key: str = "test-admin-secret",
    rate_limit_requests: int = 100,
    max_body_bytes: int = 65536,
) -> Settings:
    db_file = tmp_path / "test_analytics.db"
    return Settings(
        app_name="Dr. Net Analytics API (Test)",
        app_version="1.0.0-test",
        database_url=f"sqlite:///{db_file.as_posix()}",
        ingest_key=ingest_key,
        admin_key=admin_key,
        max_body_bytes=max_body_bytes,
        max_events_per_batch=50,
        rate_limit_requests=rate_limit_requests,
        rate_limit_window_seconds=60,
        cors_origins=["https://drnet.dnskube.com"],
        log_level="WARNING",
    )


def _sample_batch(
    *,
    install_id: str | None = None,
    session_id: str | None = None,
    language: str = "en",
    events: list[dict] | None = None,
) -> dict:
    now_iso = datetime.now(timezone.utc).isoformat()
    return {
        "install_id": install_id or str(uuid.uuid4()),
        "session_id": session_id or str(uuid.uuid4()),
        "app_version": "1.0.15+16",
        "platform": "android",
        "os_version": "14",
        "language": language,
        "sent_at": now_iso,
        "events": events
        if events is not None
        else [
            {
                "event_id": str(uuid.uuid4()),
                "name": "auto_test_completed",
                "timestamp": now_iso,
                "screen": "auto_test",
                "properties": {
                    "connection_type": "wifi",
                    "has_ip": True,
                    "issues_count": 2,
                    "issue_codes": ["weak_wifi", "isp_dns_degraded"],
                    "duration_ms": 14200,
                    "ssid": "MyPrivateHomeWifi",  # must be stripped!
                    "ip_address": "192.168.1.42",  # must be stripped!
                },
            }
        ],
    }


def test_health_endpoint(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["database"] == "ok"


def test_ingest_idempotent_and_privacy_sanitization(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    batch = _sample_batch()
    with TestClient(app) as client:
        first = client.post("/v1/events", json=batch)
        assert first.status_code == 202
        assert first.json() == {
            "status": "accepted",
            "received": 1,
            "inserted": 1,
            "duplicates": 0,
        }

        # Re-posting the identical batch (simulating client retry after dropped ACK)
        retry = client.post("/v1/events", json=batch)
        assert retry.status_code == 202
        assert retry.json() == {
            "status": "accepted",
            "received": 1,
            "inserted": 0,
            "duplicates": 1,
        }

        # Verify sensitive properties (ssid, ip_address) were stripped before storage
        events_resp = client.get(
            "/v1/stats/events",
            headers={"X-Admin-Key": "test-admin-secret"},
        )
        assert events_resp.status_code == 200
        stored = events_resp.json()
        assert len(stored) == 1
        props = stored[0]["properties"]
        assert "ssid" not in props
        assert "ip_address" not in props
        assert props["connection_type"] == "wifi"
        assert props["issue_codes"] == ["weak_wifi", "isp_dns_degraded"]


def test_ingest_key_enforcement(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, ingest_key="secret-write-key"))
    batch = _sample_batch()
    with TestClient(app) as client:
        denied = client.post("/v1/events", json=batch)
        assert denied.status_code == 401

        wrong = client.post(
            "/v1/events",
            json=batch,
            headers={"X-Ingest-Key": "wrong-key"},
        )
        assert wrong.status_code == 401

        allowed = client.post(
            "/v1/events",
            json=batch,
            headers={"X-Ingest-Key": "secret-write-key"},
        )
        assert allowed.status_code == 202


def test_validation_and_body_size_limit(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, max_body_bytes=1024))
    with TestClient(app) as client:
        # Empty events list rejected
        empty_resp = client.post("/v1/events", json=_sample_batch(events=[]))
        assert empty_resp.status_code == 422

        # Invalid install_id rejected
        bad_uuid = _sample_batch()
        bad_uuid["install_id"] = "not-a-uuid"
        bad_resp = client.post("/v1/events", json=bad_uuid)
        assert bad_resp.status_code == 422

        # Oversized body rejected with 413
        oversized = _sample_batch()
        oversized["events"][0]["properties"]["pad"] = "x" * 2000
        big_resp = client.post("/v1/events", json=oversized)
        assert big_resp.status_code == 413


def test_rate_limiting(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, rate_limit_requests=2))
    with TestClient(app) as client:
        assert client.post("/v1/events", json=_sample_batch()).status_code == 202
        assert client.post("/v1/events", json=_sample_batch()).status_code == 202
        third = client.post("/v1/events", json=_sample_batch())
        assert third.status_code == 429


def test_stats_overview_daily_and_admin_auth(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, admin_key="admin-123"))
    now_iso = datetime.now(timezone.utc).isoformat()
    install_a = str(uuid.uuid4())
    install_b = str(uuid.uuid4())

    batch_a = _sample_batch(
        install_id=install_a,
        language="ar",
        events=[
            {
                "event_id": str(uuid.uuid4()),
                "name": "tab_viewed",
                "timestamp": now_iso,
                "screen": "dns",
                "properties": {"tab": "dns", "from_tab": "auto_test"},
            },
            {
                "event_id": str(uuid.uuid4()),
                "name": "speedtest_completed",
                "timestamp": now_iso,
                "screen": "speed",
                "properties": {
                    "connection_type": "wifi",
                    "download_mbps": 120.0,
                    "upload_mbps": 40.0,
                    "ping_ms": 18.0,
                },
            },
        ],
    )
    batch_b = _sample_batch(
        install_id=install_b,
        language="de",
        events=[
            {
                "event_id": str(uuid.uuid4()),
                "name": "auto_test_completed",
                "timestamp": now_iso,
                "screen": "auto_test",
                "properties": {
                    "connection_type": "cellular",
                    "has_ip": True,
                    "issues_count": 1,
                    "issue_codes": ["weak_mobile"],
                    "duration_ms": 12500,
                },
            },
            {
                "event_id": str(uuid.uuid4()),
                "name": "speedtest_completed",
                "timestamp": now_iso,
                "screen": "speed",
                "properties": {
                    "connection_type": "cellular",
                    "download_mbps": 80.0,
                    "upload_mbps": 20.0,
                    "ping_ms": 32.0,
                },
            },
        ],
    )

    with TestClient(app) as client:
        # Missing admin key -> 401
        assert client.get("/v1/stats/overview").status_code == 401

        assert client.post("/v1/events", json=batch_a).status_code == 202
        assert client.post("/v1/events", json=batch_b).status_code == 202

        headers = {"X-Admin-Key": "admin-123"}
        overview = client.get("/v1/stats/overview?days=7", headers=headers)
        assert overview.status_code == 200
        data = overview.json()

        assert data["total_events"] == 4
        assert data["unique_installs"] == 2
        assert data["unique_sessions"] == 2
        assert {item["key"]: item["count"] for item in data["languages"]} == {"ar": 1, "de": 1}
        assert {item["key"]: item["count"] for item in data["tabs_viewed"]} == {"dns": 1}
        assert {item["key"]: item["count"] for item in data["auto_test_issues"]} == {"weak_mobile": 1}
        assert data["speedtest"]["completed_count"] == 2
        assert data["speedtest"]["avg_download_mbps"] == 100.0
        assert data["speedtest"]["avg_upload_mbps"] == 30.0
        assert data["speedtest"]["avg_ping_ms"] == 25.0

        daily = client.get("/v1/stats/daily?days=7", headers=headers)
        assert daily.status_code == 200
        series = daily.json()["series"]
        assert len(series) == 1
        assert series[0]["events"] == 4
        assert series[0]["unique_installs"] == 2
