"""Database engine, session management, and schema initialization.

Supports both SQLite (WAL mode, default) and PostgreSQL via DATABASE_URL.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import Engine, create_engine, delete, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """Declarative base for SQLAlchemy ORM models."""


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    if not database_url.startswith("sqlite:///"):
        return
    file_path = database_url.removeprefix("sqlite:///")
    if file_path in ("", ":memory:"):
        return
    parent = Path(file_path).resolve().parent
    parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str) -> Engine:
    _ensure_sqlite_parent_dir(database_url)
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(
        database_url,
        connect_args=connect_args,
        pool_pre_ping=True,
        future=True,
    )

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA busy_timeout=5000;")
            cursor.close()

    return engine


class DatabaseManager:
    """Holds the active SQLAlchemy engine and session factory."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.engine = create_db_engine(database_url)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )

    @property
    def dialect_name(self) -> str:
        return self.engine.dialect.name

    def init_db(self) -> None:
        from app import models  # noqa: F401 - register ORM metadata

        Base.metadata.create_all(bind=self.engine)
        self._ensure_schema_upgrades()

    def _ensure_schema_upgrades(self) -> None:
        """Apply safe, idempotent column additions for pre-existing tables."""
        inspector = inspect(self.engine)
        if not inspector.has_table("analytics_events"):
            return
        existing_columns = {col["name"] for col in inspector.get_columns("analytics_events")}
        if "source_ip" not in existing_columns:
            with self.engine.begin() as conn:
                conn.execute(
                    text("ALTER TABLE analytics_events ADD COLUMN source_ip VARCHAR(45)")
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_analytics_events_source_ip "
                        "ON analytics_events (source_ip)"
                    )
                )

    def purge_expired_events(self, retention_days: int) -> int:
        """Delete analytics events and heartbeats older than `retention_days`."""
        if retention_days <= 0:
            return 0
        from app.models import AnalyticsEventRecord, HeartbeatRecord

        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        with self.session_factory() as db:
            events_result = db.execute(
                delete(AnalyticsEventRecord).where(
                    AnalyticsEventRecord.received_at < cutoff
                )
            )
            heartbeats_result = db.execute(
                delete(HeartbeatRecord).where(
                    HeartbeatRecord.received_at < cutoff
                )
            )
            db.commit()
            return int(events_result.rowcount or 0) + int(heartbeats_result.rowcount or 0)

    def check_health(self) -> bool:
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    def get_session(self) -> Generator[Session, None, None]:
        db = self.session_factory()
        try:
            yield db
        finally:
            db.close()

    def dispose(self) -> None:
        self.engine.dispose()
