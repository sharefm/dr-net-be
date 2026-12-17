"""End-to-end API tests for Dr. Net Analytics Backend."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.config import Settings
from app.main import create_app
from app.models import AnalyticsEventRecord, HeartbeatRecord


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


def test_source_ip_stored_and_filterable(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        resp_a = client.post(
            "/v1/events",
            json=_sample_batch(),
            headers={"X-Forwarded-For": "203.0.113.10, 10.0.0.1"},
        )
        assert resp_a.status_code == 202

        resp_b = client.post(
            "/v1/events",
            json=_sample_batch(),
            headers={"X-Real-IP": "2001:db8::42"},
        )
        assert resp_b.status_code == 202

        headers = {"X-Admin-Key": "test-admin-secret"}
        all_events = client.get("/v1/stats/events", headers=headers).json()
        assert len(all_events) == 2
        ips = {e["source_ip"] for e in all_events}
        assert ips == {"203.0.113.10", "2001:db8::42"}

        filtered = client.get(
            "/v1/stats/events?source_ip=203.0.113.10",
            headers=headers,
        ).json()
        assert len(filtered) == 1
        assert filtered[0]["source_ip"] == "203.0.113.10"


def test_events_retained_for_30_days_only(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    old_id = str(uuid.uuid4())
    recent_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    with TestClient(app) as client:
        # Insert one event older than 30 days and one within 30 days directly into DB
        with app.state.db_manager.session_factory() as db:
            db.add_all(
                [
                    AnalyticsEventRecord(
                        event_id=old_id,
                        install_id=str(uuid.uuid4()),
                        session_id=str(uuid.uuid4()),
                        event_name="app_opened",
                        screen="home",
                        app_version="1.0.0",
                        platform="android",
                        os_version="14",
                        language="en",
                        source_ip="198.51.100.1",
                        properties={},
                        client_ts=now - timedelta(days=31),
                        received_at=now - timedelta(days=31),
                    ),
                    AnalyticsEventRecord(
                        event_id=recent_id,
                        install_id=str(uuid.uuid4()),
                        session_id=str(uuid.uuid4()),
                        event_name="app_opened",
                        screen="home",
                        app_version="1.0.0",
                        platform="android",
                        os_version="14",
                        language="en",
                        source_ip="198.51.100.2",
                        properties={},
                        client_ts=now - timedelta(days=29),
                        received_at=now - timedelta(days=29),
                    ),
                ]
            )
            db.commit()

    # Re-starting app lifespan runs startup 30-day retention cleanup
    app_restarted = create_app(settings)
    with TestClient(app_restarted) as client:
        stored = client.get(
            "/v1/stats/events",
            headers={"X-Admin-Key": "test-admin-secret"},
        ).json()
        assert [e["event_id"] for e in stored] == [recent_id]


def test_schema_upgrade_adds_source_ip_to_existing_table(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    legacy_engine = create_engine(db_url)
    with legacy_engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE analytics_events (
                    event_id VARCHAR(36) PRIMARY KEY,
                    install_id VARCHAR(36) NOT NULL,
                    session_id VARCHAR(36) NOT NULL,
                    event_name VARCHAR(64) NOT NULL,
                    screen VARCHAR(64) NOT NULL,
                    app_version VARCHAR(32) NOT NULL,
                    platform VARCHAR(24) NOT NULL,
                    os_version VARCHAR(64) NOT NULL,
                    language VARCHAR(16) NOT NULL,
                    properties JSON NOT NULL,
                    client_ts DATETIME NOT NULL,
                    received_at DATETIME NOT NULL
                )
                """
            )
        )
    legacy_engine.dispose()

    settings = Settings(
        app_name="Dr. Net Analytics API (Test)",
        app_version="1.0.0-test",
        database_url=db_url,
        ingest_key="",
        admin_key="test-admin-secret",
        max_body_bytes=65536,
        max_events_per_batch=50,
        rate_limit_requests=100,
        rate_limit_window_seconds=60,
        cors_origins=["https://drnet.dnskube.com"],
        log_level="WARNING",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.post(
            "/v1/events",
            json=_sample_batch(),
            headers={"X-Forwarded-For": "198.51.100.77"},
        )
        assert resp.status_code == 202
        stored = client.get(
            "/v1/stats/events",
            headers={"X-Admin-Key": "test-admin-secret"},
        ).json()
        assert len(stored) == 1
        assert stored[0]["source_ip"] == "198.51.100.77"


def _sample_heartbeat(
    *,
    heartbeat_id: str | None = None,
    install_id: str | None = None,
    connection_type: str = "wifi",
    language: str = "en",
) -> dict:
    payload: dict = {
        "install_id": install_id or str(uuid.uuid4()),
        "app_version": "1.0.19+20",
        "platform": "android",
        "os_version": "15",
        "language": language,
        "connection_type": connection_type,
        "sent_at": datetime.now(timezone.utc).isoformat(),
    }
    if heartbeat_id is not None:
        payload["heartbeat_id"] = heartbeat_id
    return payload


def test_heartbeat_ingest_idempotent_and_stats(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, admin_key="admin-hb"))
    hb_id = str(uuid.uuid4())
    install_a = str(uuid.uuid4())
    install_b = str(uuid.uuid4())

    with TestClient(app) as client:
        hb1 = _sample_heartbeat(
            heartbeat_id=hb_id,
            install_id=install_a,
            connection_type="wifi",
            language="ar",
        )
        first = client.post(
            "/v1/heartbeat",
            json=hb1,
            headers={"X-Forwarded-For": "203.0.113.55"},
        )
        assert first.status_code == 202
        body1 = first.json()
        assert body1["status"] == "ok"
        assert body1["heartbeat_id"] == hb_id
        assert body1["duplicate"] is False

        # Re-posting the same heartbeat_id is idempotent
        dup = client.post("/v1/heartbeat", json=hb1)
        assert dup.status_code == 202
        assert dup.json()["duplicate"] is True

        # Posting without heartbeat_id auto-generates one
        hb2 = _sample_heartbeat(
            install_id=install_b,
            connection_type="cellular",
            language="en",
        )
        second = client.post(
            "/v1/heartbeat",
            json=hb2,
            headers={"X-Real-IP": "2001:db8::99"},
        )
        assert second.status_code == 202
        assert second.json()["duplicate"] is False

        headers = {"X-Admin-Key": "admin-hb"}
        recent = client.get("/v1/stats/heartbeats", headers=headers)
        assert recent.status_code == 200
        rows = recent.json()
        assert len(rows) == 2
        assert {r["source_ip"] for r in rows} == {"203.0.113.55", "2001:db8::99"}

        filtered = client.get(
            f"/v1/stats/heartbeats?install_id={install_a}",
            headers=headers,
        ).json()
        assert len(filtered) == 1
        assert filtered[0]["heartbeat_id"] == hb_id

        summary = client.get("/v1/stats/heartbeats/summary?days=7", headers=headers)
        assert summary.status_code == 200
        s = summary.json()
        assert s["total_heartbeats"] == 2
        assert s["unique_installs"] == 2
        assert s["active_last_24h"] == 2
        assert {c["key"]: c["count"] for c in s["connection_types"]} == {
            "wifi": 1,
            "cellular": 1,
        }


def test_heartbeat_validation_and_ingest_key(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, ingest_key="hb-secret"))
    with TestClient(app) as client:
        # Missing ingest key -> 401
        assert client.post("/v1/heartbeat", json=_sample_heartbeat()).status_code == 401

        headers = {"X-Ingest-Key": "hb-secret"}
        # Invalid connection_type -> 422
        bad = _sample_heartbeat(connection_type="bluetooth_mesh")
        assert client.post("/v1/heartbeat", json=bad, headers=headers).status_code == 422

        # Invalid install_id -> 422
        bad_id = _sample_heartbeat()
        bad_id["install_id"] = "not-a-uuid"
        assert client.post("/v1/heartbeat", json=bad_id, headers=headers).status_code == 422

        # Valid -> 202
        ok = client.post("/v1/heartbeat", json=_sample_heartbeat(), headers=headers)
        assert ok.status_code == 202


def test_heartbeats_retained_for_30_days_only(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings)
    old_hb = str(uuid.uuid4())
    recent_hb = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    with TestClient(app):
        with app.state.db_manager.session_factory() as db:
            db.add_all(
                [
                    HeartbeatRecord(
                        heartbeat_id=old_hb,
                        install_id=str(uuid.uuid4()),
                        app_version="1.0.19+20",
                        platform="android",
                        os_version="15",
                        language="en",
                        connection_type="wifi",
                        source_ip="198.51.100.1",
                        client_ts=now - timedelta(days=31),
                        received_at=now - timedelta(days=31),
                    ),
                    HeartbeatRecord(
                        heartbeat_id=recent_hb,
                        install_id=str(uuid.uuid4()),
                        app_version="1.0.19+20",
                        platform="android",
                        os_version="15",
                        language="en",
                        connection_type="cellular",
                        source_ip="198.51.100.2",
                        client_ts=now - timedelta(days=5),
                        received_at=now - timedelta(days=5),
                    ),
                ]
            )
            db.commit()

    app_restarted = create_app(settings)
    with TestClient(app_restarted) as client:
        stored = client.get(
            "/v1/stats/heartbeats",
            headers={"X-Admin-Key": "test-admin-secret"},
        ).json()
        assert [h["heartbeat_id"] for h in stored] == [recent_hb]
