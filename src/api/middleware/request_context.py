"""Request context: correlation id, structured access log, RED metrics.

Cardinality control
-------------------
Metric labels must stay low-cardinality or Prometheus (and our memory) dies.
Raw URLs contain UUIDs (``/api/sessions/3fa8...``) which would create one label
series per session forever. ``normalize_path`` rewrites identifiers to ``:id``
so the label space stays bounded by *route shape*, not by traffic.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from core.logging import bind_request, get_logger, request_id_var, reset_request
from core.metrics import HTTP_IN_FLIGHT, HTTP_LATENCY, HTTP_REQUESTS

logger = get_logger(__name__)

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_HEX_ID_RE = re.compile(r"[0-9a-fA-F]{16,}")
_NUMERIC_RE = re.compile(r"/\d+(?=/|$)")

# Paths whose metrics would still be unbounded or uninteresting.
_EXEMPT_PATHS = {"/api/metrics"}


def normalize_path(path: str) -> str:
    """Replace identifiers with ``:id`` so metric labels are route-shaped."""
    if path in _EXEMPT_PATHS:
        return path
    path = _UUID_RE.sub(":id", path)
    path = _HEX_ID_RE.sub(":id", path)
    path = _NUMERIC_RE.sub("/:id", path)
    return path


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Propagates ``X-Request-ID``, logs every request, records RED metrics."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("X-Request-ID", "")
        request_id = incoming[:64] if incoming else uuid.uuid4().hex
        token = bind_request(request_id)
        started = time.perf_counter()
        status_code = 500
        HTTP_IN_FLIGHT.inc()

        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            duration = time.perf_counter() - started
            HTTP_IN_FLIGHT.dec()
            path = normalize_path(request.url.path)
            method = request.method
            HTTP_REQUESTS.labels(method=method, path=path, status=str(status_code)).inc()
            HTTP_LATENCY.labels(method=method, path=path).observe(duration)
            logger.info(
                "http.request",
                extra={
                    "method": method,
                    "path": path,
                    "raw_path": request.url.path,
                    "status": status_code,
                    "duration_ms": round(duration * 1000, 2),
                    "client": request.client.host if request.client else "-",
                },
            )
            reset_request(token)


def current_request_id() -> str:
    """Convenience for services that want to echo the correlation id."""
    return request_id_var.get()
