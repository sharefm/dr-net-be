"""Background healthcheck heartbeat ingestion endpoint: POST /v1/heartbeat."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import DatabaseManager
from app.models import HeartbeatRecord
from app.schemas import HeartbeatRequest, HeartbeatResponse
from app.security import SlidingWindowRateLimiter, get_client_ip, verify_ingest_key

router = APIRouter(prefix="/v1", tags=["heartbeat"])


def _insert_heartbeat_idempotent(
    db: Session,
    dialect_name: str,
    row: dict,
) -> bool:
    """Insert a heartbeat record idempotently; returns True if inserted, False if duplicate."""
    if dialect_name == "sqlite":
        stmt = (
            sqlite_insert(HeartbeatRecord)
            .values(row)
            .on_conflict_do_nothing(index_elements=["heartbeat_id"])
        )
        result = db.execute(stmt)
        db.commit()
        return int(result.rowcount or 0) > 0

    if dialect_name == "postgresql":
        stmt = (
            pg_insert(HeartbeatRecord)
            .values(row)
            .on_conflict_do_nothing(index_elements=["heartbeat_id"])
        )
        result = db.execute(stmt)
        db.commit()
        return int(result.rowcount or 0) > 0

    existing = db.get(HeartbeatRecord, row["heartbeat_id"])
    if existing is not None:
        return False
    db.add(HeartbeatRecord(**row))
    db.commit()
    return True


@router.post(
    "/heartbeat",
    response_model=HeartbeatResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ingest a lightweight periodic background healthcheck heartbeat",
)
def ingest_heartbeat(payload: HeartbeatRequest, request: Request) -> HeartbeatResponse:
    settings: Settings = request.app.state.settings
    db_manager: DatabaseManager = request.app.state.db_manager
    limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter

    verify_ingest_key(request, settings)

    client_ip = get_client_ip(request)
    install_id_str = str(payload.install_id)
    if not limiter.allow(f"ip:{client_ip}") or not limiter.allow(f"install:{install_id_str}"):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded; please retry later",
        )

    received_at = datetime.now(timezone.utc)
    heartbeat_id_str = str(payload.heartbeat_id or uuid.uuid4())
    source_ip = client_ip[:45] if client_ip and client_ip != "unknown" else None

    row = {
        "heartbeat_id": heartbeat_id_str,
        "install_id": install_id_str,
        "app_version": payload.app_version,
        "platform": payload.platform,
        "os_version": payload.os_version,
        "language": payload.language,
        "connection_type": payload.connection_type,
        "source_ip": source_ip,
        "client_ts": payload.sent_at or received_at,
        "received_at": received_at,
    }

    db_gen = db_manager.get_session()
    db = next(db_gen)
    try:
        inserted = _insert_heartbeat_idempotent(db, db_manager.dialect_name, row)
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass

    return HeartbeatResponse(
        status="ok",
        heartbeat_id=heartbeat_id_str,
        duplicate=not inserted,
        server_time=received_at,
    )
