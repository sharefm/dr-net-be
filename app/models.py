"""ORM models for Dr. Net anonymous analytics storage."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AnalyticsEventRecord(Base):
    """Append-only table storing anonymized Dr. Net user interaction events."""

    __tablename__ = "analytics_events"

    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    install_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    event_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    screen: Mapped[str] = mapped_column(String(64), nullable=False)
    app_version: Mapped[str] = mapped_column(String(32), nullable=False)
    platform: Mapped[str] = mapped_column(String(24), nullable=False)
    os_version: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    source_ip: Mapped[str | None] = mapped_column(String(45), nullable=True, index=True)
    properties: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    client_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )

    __table_args__ = (
        Index("idx_analytics_event_name_received", "event_name", "received_at"),
        Index("idx_analytics_install_received", "install_id", "received_at"),
    )


class HeartbeatRecord(Base):
    """Stores periodic privacy-safe background healthcheck heartbeats from Dr. Net."""

    __tablename__ = "heartbeats"

    heartbeat_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    install_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    app_version: Mapped[str] = mapped_column(String(32), nullable=False)
    platform: Mapped[str] = mapped_column(String(24), nullable=False)
    os_version: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    connection_type: Mapped[str] = mapped_column(String(24), nullable=False, default="unknown")
    source_ip: Mapped[str | None] = mapped_column(String(45), nullable=True, index=True)
    client_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )

    __table_args__ = (
        Index("idx_heartbeats_install_received", "install_id", "received_at"),
    )
