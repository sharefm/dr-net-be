"""Admin analytics reporting endpoints: /v1/stats/*."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Query, Request
from sqlalchemy import desc, select

from app.config import Settings
from app.database import DatabaseManager
from app.models import AnalyticsEventRecord, HeartbeatRecord
from app.schemas import (
    CountItem,
    DailyStatsPoint,
    DailyStatsResponse,
    HeartbeatSummaryResponse,
    OverviewStatsResponse,
    SpeedtestSummary,
    StoredEventOut,
    StoredHeartbeatOut,
)
from app.security import verify_admin_key

router = APIRouter(prefix="/v1/stats", tags=["analytics"])


def _sorted_counts(counter: Counter[str], limit: int = 25) -> list[CountItem]:
    return [CountItem(key=k, count=v) for k, v in counter.most_common(limit)]


@router.get(
    "/overview",
    response_model=OverviewStatsResponse,
    summary="Aggregated overview metrics for Dr. Net",
)
def get_overview_stats(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
) -> OverviewStatsResponse:
    settings: Settings = request.app.state.settings
    db_manager: DatabaseManager = request.app.state.db_manager
    verify_admin_key(request, settings)

    since = datetime.now(timezone.utc) - timedelta(days=days)

    db_gen = db_manager.get_session()
    db = next(db_gen)
    try:
        stmt = select(AnalyticsEventRecord).where(AnalyticsEventRecord.received_at >= since)
        records = db.scalars(stmt).all()
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass

    installs: set[str] = set()
    sessions: set[str] = set()
    by_name: Counter[str] = Counter()
    tabs_viewed: Counter[str] = Counter()
    languages: Counter[str] = Counter()
    app_versions: Counter[str] = Counter()
    os_versions: Counter[str] = Counter()
    auto_issues: Counter[str] = Counter()

    dl_samples: list[float] = []
    ul_samples: list[float] = []
    ping_samples: list[float] = []

    # Track per-install latest metadata for fair language/version distribution
    install_lang: dict[str, str] = {}
    install_app_ver: dict[str, str] = {}
    install_os_ver: dict[str, str] = {}

    for rec in records:
        installs.add(rec.install_id)
        sessions.add(rec.session_id)
        by_name[rec.event_name] += 1

        install_lang[rec.install_id] = rec.language
        install_app_ver[rec.install_id] = rec.app_version
        install_os_ver[rec.install_id] = rec.os_version

        props = rec.properties if isinstance(rec.properties, dict) else {}

        if rec.event_name == "tab_viewed":
            tab = str(props.get("tab") or rec.screen)
            tabs_viewed[tab] += 1
        elif rec.event_name == "auto_test_completed":
            codes = props.get("issue_codes")
            if isinstance(codes, list):
                if not codes:
                    auto_issues["healthy"] += 1
                else:
                    for code in codes:
                        auto_issues[str(code)] += 1
        elif rec.event_name == "speedtest_completed":
            dl = props.get("download_mbps")
            ul = props.get("upload_mbps")
            pg = props.get("ping_ms")
            if isinstance(dl, (int, float)):
                dl_samples.append(float(dl))
            if isinstance(ul, (int, float)):
                ul_samples.append(float(ul))
            if isinstance(pg, (int, float)):
                ping_samples.append(float(pg))

    for lang in install_lang.values():
        languages[lang] += 1
    for ver in install_app_ver.values():
        app_versions[ver] += 1
    for os_ver in install_os_ver.values():
        os_versions[os_ver] += 1

    speed_summary = SpeedtestSummary(
        completed_count=len(dl_samples),
        avg_download_mbps=round(sum(dl_samples) / len(dl_samples), 2) if dl_samples else None,
        avg_upload_mbps=round(sum(ul_samples) / len(ul_samples), 2) if ul_samples else None,
        avg_ping_ms=round(sum(ping_samples) / len(ping_samples), 2) if ping_samples else None,
    )

    return OverviewStatsResponse(
        days=days,
        total_events=len(records),
        unique_installs=len(installs),
        unique_sessions=len(sessions),
        events_by_name=_sorted_counts(by_name),
        tabs_viewed=_sorted_counts(tabs_viewed),
        languages=_sorted_counts(languages),
        app_versions=_sorted_counts(app_versions),
        os_versions=_sorted_counts(os_versions),
        auto_test_issues=_sorted_counts(auto_issues),
        speedtest=speed_summary,
    )


@router.get(
    "/daily",
    response_model=DailyStatsResponse,
    summary="Daily active installs, sessions, and events time series",
)
def get_daily_stats(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
) -> DailyStatsResponse:
    settings: Settings = request.app.state.settings
    db_manager: DatabaseManager = request.app.state.db_manager
    verify_admin_key(request, settings)

    since = datetime.now(timezone.utc) - timedelta(days=days)

    db_gen = db_manager.get_session()
    db = next(db_gen)
    try:
        stmt = select(
            AnalyticsEventRecord.received_at,
            AnalyticsEventRecord.install_id,
            AnalyticsEventRecord.session_id,
        ).where(AnalyticsEventRecord.received_at >= since)
        rows = db.execute(stmt).all()
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass

    event_counts: dict[str, int] = defaultdict(int)
    daily_installs: dict[str, set[str]] = defaultdict(set)
    daily_sessions: dict[str, set[str]] = defaultdict(set)

    for received_at, install_id, session_id in rows:
        day_key = received_at.astimezone(timezone.utc).strftime("%Y-%m-%d")
        event_counts[day_key] += 1
        daily_installs[day_key].add(install_id)
        daily_sessions[day_key].add(session_id)

    series = [
        DailyStatsPoint(
            date=day,
            events=event_counts[day],
            unique_installs=len(daily_installs[day]),
            unique_sessions=len(daily_sessions[day]),
        )
        for day in sorted(event_counts.keys())
    ]

    return DailyStatsResponse(days=days, series=series)


@router.get(
    "/events",
    response_model=list[StoredEventOut],
    summary="Inspect recent stored analytics events",
)
def list_recent_events(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    event_name: str | None = Query(default=None, max_length=64),
    install_id: str | None = Query(default=None, max_length=36),
    source_ip: str | None = Query(default=None, max_length=45),
) -> list[StoredEventOut]:
    settings: Settings = request.app.state.settings
    db_manager: DatabaseManager = request.app.state.db_manager
    verify_admin_key(request, settings)

    db_gen = db_manager.get_session()
    db = next(db_gen)
    try:
        stmt = select(AnalyticsEventRecord)
        if event_name:
            stmt = stmt.where(AnalyticsEventRecord.event_name == event_name)
        if install_id:
            stmt = stmt.where(AnalyticsEventRecord.install_id == install_id)
        if source_ip:
            stmt = stmt.where(AnalyticsEventRecord.source_ip == source_ip)
        stmt = stmt.order_by(desc(AnalyticsEventRecord.received_at)).limit(limit)
        records = db.scalars(stmt).all()
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass

    return [
        StoredEventOut(
            event_id=r.event_id,
            install_id=r.install_id,
            session_id=r.session_id,
            event_name=r.event_name,
            screen=r.screen,
            app_version=r.app_version,
            platform=r.platform,
            os_version=r.os_version,
            language=r.language,
            source_ip=r.source_ip,
            properties=r.properties if isinstance(r.properties, dict) else {},
            client_ts=r.client_ts,
            received_at=r.received_at,
        )
        for r in records
    ]


@router.get(
    "/heartbeats",
    response_model=list[StoredHeartbeatOut],
    summary="Inspect recent stored background heartbeats",
)
def list_recent_heartbeats(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    install_id: str | None = Query(default=None, max_length=36),
    source_ip: str | None = Query(default=None, max_length=45),
) -> list[StoredHeartbeatOut]:
    settings: Settings = request.app.state.settings
    db_manager: DatabaseManager = request.app.state.db_manager
    verify_admin_key(request, settings)

    db_gen = db_manager.get_session()
    db = next(db_gen)
    try:
        stmt = select(HeartbeatRecord)
        if install_id:
            stmt = stmt.where(HeartbeatRecord.install_id == install_id)
        if source_ip:
            stmt = stmt.where(HeartbeatRecord.source_ip == source_ip)
        stmt = stmt.order_by(desc(HeartbeatRecord.received_at)).limit(limit)
        records = db.scalars(stmt).all()
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass

    return [
        StoredHeartbeatOut(
            heartbeat_id=r.heartbeat_id,
            install_id=r.install_id,
            app_version=r.app_version,
            platform=r.platform,
            os_version=r.os_version,
            language=r.language,
            connection_type=r.connection_type,
            source_ip=r.source_ip,
            client_ts=r.client_ts,
            received_at=r.received_at,
        )
        for r in records
    ]


@router.get(
    "/heartbeats/summary",
    response_model=HeartbeatSummaryResponse,
    summary="Aggregated background heartbeat metrics",
)
def get_heartbeat_summary(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
) -> HeartbeatSummaryResponse:
    settings: Settings = request.app.state.settings
    db_manager: DatabaseManager = request.app.state.db_manager
    verify_admin_key(request, settings)

    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    since_24h = now - timedelta(hours=24)

    db_gen = db_manager.get_session()
    db = next(db_gen)
    try:
        stmt = select(HeartbeatRecord).where(HeartbeatRecord.received_at >= since)
        records = db.scalars(stmt).all()
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass

    installs: set[str] = set()
    active_24h: set[str] = set()
    conn_types: Counter[str] = Counter()
    install_app_ver: dict[str, str] = {}
    install_os_ver: dict[str, str] = {}
    install_lang: dict[str, str] = {}

    for rec in records:
        installs.add(rec.install_id)
        rec_ts = (
            rec.received_at.replace(tzinfo=timezone.utc)
            if rec.received_at.tzinfo is None
            else rec.received_at.astimezone(timezone.utc)
        )
        if rec_ts >= since_24h:
            active_24h.add(rec.install_id)
        conn_types[rec.connection_type] += 1
        install_app_ver[rec.install_id] = rec.app_version
        install_os_ver[rec.install_id] = rec.os_version
        install_lang[rec.install_id] = rec.language

    app_versions: Counter[str] = Counter(install_app_ver.values())
    os_versions: Counter[str] = Counter(install_os_ver.values())
    languages: Counter[str] = Counter(install_lang.values())

    return HeartbeatSummaryResponse(
        days=days,
        total_heartbeats=len(records),
        unique_installs=len(installs),
        active_last_24h=len(active_24h),
        connection_types=_sorted_counts(conn_types),
        app_versions=_sorted_counts(app_versions),
        os_versions=_sorted_counts(os_versions),
        languages=_sorted_counts(languages),
    )
