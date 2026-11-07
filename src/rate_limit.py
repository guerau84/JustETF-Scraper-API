#!/usr/bin/env python3
"""
rate_limit - dependency-free ASGI rate limiting middleware.

Sliding-window counter keyed by client IP. Configured with:

- ETF_API_RATE_LIMIT   requests per minute per IP (default 30, 0 disables)
- ETF_API_TRUST_PROXY  honour X-Forwarded-For (default false)

The limiter is per process. With multiple workers a shared store (e.g. Redis)
would be required; run with `--workers 1` initially.
"""
import os
import threading
import time
from collections import deque
from typing import Deque, Dict, Optional, Set

from starlette.responses import JSONResponse


DEFAULT_RATE_LIMIT_PER_MINUTE = 30
WINDOW_SECONDS = 60.0
SWEEP_INTERVAL_SECONDS = 60.0

EXCLUDED_PATHS = {"/", "/health", "/docs", "/redoc", "/openapi.json"}
EXCLUDED_PREFIXES = ("/docs/", "/redoc/")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


class RateLimitMiddleware:
    """Sliding-window per-IP rate limiter (ASGI middleware)."""

    def __init__(self, app, limit: Optional[int] = None,
                 window: float = WINDOW_SECONDS,
                 trust_proxy: Optional[bool] = None,
                 excluded_paths: Optional[Set[str]] = None):
        self.app = app
        self.limit = int(limit) if limit is not None else _env_int(
            "ETF_API_RATE_LIMIT", DEFAULT_RATE_LIMIT_PER_MINUTE)
        self.window = float(window)
        self.trust_proxy = (_env_bool("ETF_API_TRUST_PROXY")
                            if trust_proxy is None else bool(trust_proxy))
        self.excluded_paths = (set(EXCLUDED_PATHS)
                               if excluded_paths is None else set(excluded_paths))
        self._hits: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()
        self._last_sweep = time.monotonic()

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET")
        if (self.limit <= 0 or method == "OPTIONS"
                or path in self.excluded_paths
                or path.startswith(EXCLUDED_PREFIXES)):
            await self.app(scope, receive, send)
            return

        client_ip = self._client_ip(scope)
        allowed, retry_after = self._check(client_ip)
        if not allowed:
            response = JSONResponse(
                {"detail": "Rate limit exceeded"},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _client_ip(self, scope) -> str:
        if self.trust_proxy:
            headers = dict(scope.get("headers") or [])
            forwarded = headers.get(b"x-forwarded-for")
            if forwarded:
                return forwarded.decode("latin-1").split(",")[0].strip()
        client = scope.get("client")
        if client and client[0]:
            return str(client[0])
        return "unknown"

    def _check(self, client_ip: str):
        """Record a hit. Returns (allowed, retry_after_seconds)."""
        now = time.monotonic()
        with self._lock:
            self._sweep(now)
            hits = self._hits.setdefault(client_ip, deque())
            cutoff = now - self.window
            while hits and hits[0] <= cutoff:
                hits.popleft()

            if len(hits) >= self.limit:
                retry_after = max(1, int(self.window - (now - hits[0])) + 1)
                return False, retry_after

            hits.append(now)
            return True, 0

    def _sweep(self, now: float) -> None:
        """Periodically drop empty/stale IP entries to bound memory growth."""
        if now - self._last_sweep < SWEEP_INTERVAL_SECONDS:
            return
        self._last_sweep = now
        cutoff = now - self.window
        for client_ip in list(self._hits):
            hits = self._hits[client_ip]
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if not hits:
                del self._hits[client_ip]
