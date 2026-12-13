"""API key checks and in-memory sliding-window rate limiting."""

from __future__ import annotations

import secrets
import threading
import time
from collections import deque

from fastapi import HTTPException, Request, status

from app.config import Settings


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client IP / install_id."""

    def __init__(self, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        if self.max_requests <= 0:
            return True

        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = deque()
                self._buckets[key] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                return False

            bucket.append(now)

            # Opportunistic cleanup so bucket dict never grows unbounded.
            if len(self._buckets) > 10_000:
                stale = [k for k, q in self._buckets.items() if not q or q[-1] <= cutoff]
                for k in stale:
                    del self._buckets[k]

            return True

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    real_ip = request.headers.get("x-real-ip")
    if real_ip and real_ip.strip():
        return real_ip.strip()
    return request.client.host if request.client else "unknown"


def verify_ingest_key(request: Request, settings: Settings) -> None:
    """Validates X-Ingest-Key when DRNET_INGEST_KEY is configured."""
    if not settings.ingest_key:
        return
    provided = request.headers.get("x-ingest-key", "")
    if not provided or not secrets.compare_digest(provided, settings.ingest_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Ingest-Key header",
        )


def verify_admin_key(request: Request, settings: Settings) -> None:
    """Protects /v1/stats/* admin endpoints using X-Admin-Key."""
    if not settings.admin_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin stats API is disabled (DRNET_ADMIN_KEY is not configured)",
        )
    provided = request.headers.get("x-admin-key", "")
    if not provided or not secrets.compare_digest(provided, settings.admin_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Admin-Key header",
        )
