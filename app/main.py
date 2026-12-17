"""FastAPI application factory for Dr. Net Analytics Backend (https://drnet.dnskube.com)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.database import DatabaseManager
from app.routes import events, heartbeat, stats
from app.schemas import HealthResponse
from app.security import SlidingWindowRateLimiter


def create_app(settings: Settings | None = None) -> FastAPI:
    active_settings = settings or get_settings()
    logging.basicConfig(
        level=getattr(logging, active_settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    db_manager = DatabaseManager(active_settings.database_url)
    rate_limiter = SlidingWindowRateLimiter(
        max_requests=active_settings.rate_limit_requests,
        window_seconds=active_settings.rate_limit_window_seconds,
    )

    logger = logging.getLogger(__name__)

    async def _retention_cleanup_loop() -> None:
        interval = active_settings.retention_cleanup_interval_seconds
        retention_days = active_settings.retention_days
        while True:
            await asyncio.sleep(interval)
            try:
                deleted = await asyncio.to_thread(
                    db_manager.purge_expired_events, retention_days
                )
                if deleted:
                    logger.info(
                        "Purged %d analytics events older than %d days",
                        deleted,
                        retention_days,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Periodic analytics retention cleanup failed")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db_manager.init_db()
        cleanup_task: asyncio.Task[None] | None = None
        if active_settings.retention_days > 0:
            try:
                deleted = await asyncio.to_thread(
                    db_manager.purge_expired_events, active_settings.retention_days
                )
                if deleted:
                    logger.info(
                        "Startup retention cleanup purged %d analytics events older than %d days",
                        deleted,
                        active_settings.retention_days,
                    )
            except Exception:
                logger.exception("Startup analytics retention cleanup failed")

            if active_settings.retention_cleanup_interval_seconds > 0:
                cleanup_task = asyncio.create_task(_retention_cleanup_loop())
        try:
            yield
        finally:
            if cleanup_task is not None:
                cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cleanup_task
            db_manager.dispose()

    app = FastAPI(
        title=active_settings.app_name,
        version=active_settings.app_version,
        description="First-party anonymous analytics ingestion & reporting API for Dr. Net.",
        lifespan=lifespan,
    )

    app.state.settings = active_settings
    app.state.db_manager = db_manager
    app.state.rate_limiter = rate_limiter

    app.add_middleware(
        CORSMiddleware,
        allow_origins=active_settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "X-App-Version", "X-Ingest-Key", "X-Admin-Key"],
    )

    @app.middleware("http")
    async def enforce_max_body_size(request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH"):
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    if int(content_length) > active_settings.max_body_bytes:
                        return JSONResponse(
                            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                            content={
                                "detail": f"Request body exceeds limit ({active_settings.max_body_bytes} bytes)"
                            },
                        )
                except ValueError:
                    pass
            body = await request.body()
            if len(body) > active_settings.max_body_bytes:
                return JSONResponse(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    content={
                        "detail": f"Request body exceeds limit ({active_settings.max_body_bytes} bytes)"
                    },
                )
        return await call_next(request)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    def health_check() -> HealthResponse:
        db_ok = db_manager.check_health()
        return HealthResponse(
            status="ok" if db_ok else "degraded",
            database="ok" if db_ok else "error",
            version=active_settings.app_version,
        )

    app.include_router(events.router)
    app.include_router(heartbeat.router)
    app.include_router(stats.router)

    return app


app = create_app()
