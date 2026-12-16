"""Event ingestion endpoint: POST /v1/events."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import DatabaseManager
from app.models import AnalyticsEventRecord
from app.schemas import EventBatchRequest, EventBatchResponse
from app.security import SlidingWindowRateLimiter, get_client_ip, verify_ingest_key

router = APIRouter(prefix="/v1", tags=["ingestion"])


def _bulk_insert_idempotent(
    db: Session,
    dialect_name: str,
    rows: list[dict],
) -> int:
    if not rows:
        return 0

    if dialect_name == "sqlite":
        stmt = (
            sqlite_insert(AnalyticsEventRecord)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["event_id"])
        )
        result = db.execute(stmt)
        db.commit()
        return int(result.rowcount or 0)

    if dialect_name == "postgresql":
        stmt = (
            pg_insert(AnalyticsEventRecord)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["event_id"])
        )
        result = db.execute(stmt)
        db.commit()
        return int(result.rowcount or 0)

    # Generic fallback for any other SQL dialect
    inserted = 0
    for row in rows:
        existing = db.get(AnalyticsEventRecord, row["event_id"])
        if existing is None:
            db.add(AnalyticsEventRecord(**row))
            inserted += 1
    db.commit()
    return inserted


@router.post(
    "/events",
    response_model=EventBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ingest a batch of anonymous Dr. Net interaction events",
)
def ingest_events(payload: EventBatchRequest, request: Request) -> EventBatchResponse:
    settings: Settings = request.app.state.settings
    db_manager: DatabaseManager = request.app.state.db_manager
    limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter

    verify_ingest_key(request, settings)

    if len(payload.events) > settings.max_events_per_batch:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Batch exceeds maximum allowed size ({settings.max_events_per_batch} events)",
        )

    client_ip = get_client_ip(request)
    install_id_str = str(payload.install_id)
    if not limiter.allow(f"ip:{client_ip}") or not limiter.allow(f"install:{install_id_str}"):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded; please retry with backoff",
        )

    received_at = datetime.now(timezone.utc)
    session_id_str = str(payload.session_id)
    source_ip = client_ip[:45] if client_ip and client_ip != "unknown" else None

    # Deduplicate within the incoming batch itself first.
    seen_ids: set[str] = set()
    rows: list[dict] = []
    for item in payload.events:
        event_id_str = str(item.event_id)
        if event_id_str in seen_ids:
            continue
        seen_ids.add(event_id_str)
        rows.append(
            {
                "event_id": event_id_str,
                "install_id": install_id_str,
                "session_id": session_id_str,
                "event_name": item.name,
                "screen": item.screen,
                "app_version": payload.app_version,
                "platform": payload.platform,
                "os_version": payload.os_version,
                "language": payload.language,
                "source_ip": source_ip,
                "properties": item.properties,
                "client_ts": item.timestamp,
                "received_at": received_at,
            }
        )

    db_gen = db_manager.get_session()
    db = next(db_gen)
    try:
        inserted = _bulk_insert_idempotent(db, db_manager.dialect_name, rows)
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass

    received_count = len(payload.events)
    return EventBatchResponse(
        status="accepted",
        received=received_count,
        inserted=inserted,
        duplicates=max(0, received_count - inserted),
    )
