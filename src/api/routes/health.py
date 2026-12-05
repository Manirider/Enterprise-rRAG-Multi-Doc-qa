"""Health and metrics endpoints (unauthenticated by design).

* ``/api/health`` - liveness/readiness for Docker healthchecks and LB probes;
  returns 503 when a dependency is down so orchestrators can react.
* ``/api/metrics`` - Prometheus scrape endpoint. Exposed without auth because
  scrapers typically cannot inject headers; in production restrict it at the
  network layer (see docs/production.md).
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from api.dependencies import get_container
from api.schemas.admin import HealthResponse
from core.config import Settings, get_settings
from core.metrics import registry

router = APIRouter(prefix="/api", tags=["health"])

_STARTED_AT = time.time()


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Aggregate dependency health",
)
async def health(
    request: Request, settings: Settings = Depends(get_settings)
) -> HealthResponse | JSONResponse:
    container = get_container(request)
    result = await container.healthcheck()
    payload = HealthResponse(
        status=result["status"],
        version=settings.APP_VERSION,
        uptime_seconds=round(time.time() - _STARTED_AT, 3),
        checks=result["checks"],
    )
    if result["status"] != "ok":
        # 503 lets Docker/Kubernetes mark the container unhealthy and restart
        # or route traffic elsewhere instead of failing requests one by one.
        return JSONResponse(status_code=503, content=payload.model_dump(mode="json"))
    return payload


@router.get(
    "/metrics",
    summary="Prometheus metrics (text/plain; version=0.0.4)",
    response_class=PlainTextResponse,
)
async def metrics() -> PlainTextResponse:
    return PlainTextResponse(
        registry.render(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
