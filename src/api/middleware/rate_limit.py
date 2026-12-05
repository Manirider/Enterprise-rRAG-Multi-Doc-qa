"""In-memory sliding-window rate limiter.

Scope & rationale
----------------
* Protects the *expensive* paths (upload/chat) from runaway clients and naive
  scraping without introducing Redis for a single-instance deployment.
* Sliding window (not fixed bucket) - no burst-at-boundary exploit.
* Keyed by API key when present, else client IP - so one noisy IP behind a
  shared NAT cannot exhaust a legitimate API consumer's budget.
* Production multi-instance note: swap this middleware for a Redis-backed
  implementation of the same interface (see docs/scaling.md).
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from core.config import Settings
from core.logging import get_logger

logger = get_logger(__name__)

# Endpoints that must never be throttled (probes, dashboards, static docs).
_EXEMPT_PREFIXES = ("/api/health", "/api/metrics", "/api/docs", "/api/openapi", "/api/redoc")


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        super().__init__(app)
        self._settings = settings
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._max_keys = 10_000  # bound memory if keyed by attacker-controlled IPs

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if not self._settings.RATE_LIMIT_ENABLED or request.method == "OPTIONS":
            return await call_next(request)
        if request.url.path.startswith(_EXEMPT_PREFIXES):
            return await call_next(request)

        key = self._key_for(request)
        now = time.monotonic()
        window = float(self._settings.RATE_LIMIT_WINDOW_SECONDS)
        limit = self._settings.RATE_LIMIT_REQUESTS

        bucket = self._hits[key]
        cutoff = now - window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        remaining = limit - len(bucket)
        if remaining <= 0:
            retry_after = max(1, int(window - (now - bucket[0]))) if bucket else int(window)
            logger.warning(
                "ratelimit.exceeded",
                extra={"key": _mask(key), "limit": limit, "window_s": window},
            )
            return JSONResponse(
                status_code=429,
                content={
                    "detail": "Rate limit exceeded, please retry later.",
                    "code": "RATE_LIMITED",
                    "retry_after_seconds": retry_after,
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                },
            )

        bucket.append(now)
        if len(self._hits) > self._max_keys:  # memory guard
            for stale in [k for k, v in self._hits.items() if not v][:1000]:
                self._hits.pop(stale, None)

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(max(0, remaining - 1))
        return response

    def _key_for(self, request: Request) -> str:
        api_key = request.headers.get("X-API-Key")
        if api_key:
            return f"key:{api_key[:16]}"
        client = request.client
        return f"ip:{client.host if client else 'unknown'}"


def _mask(key: str) -> str:
    return key if len(key) <= 20 else f"{key[:12]}…"
