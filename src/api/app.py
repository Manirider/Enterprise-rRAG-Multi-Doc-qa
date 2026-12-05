"""Application factory - wires middleware, routes, lifespan and handlers.

Middleware order (outermost -> innermost)
-----------------------------------------
1. ``RequestContextMiddleware`` - correlation id + RED metrics around *every*
   downstream hop (including CORS/rate-limit decisions).
2. ``SecurityHeadersMiddleware`` - headers on all responses.
3. ``CORSMiddleware`` - answers preflights before any throttling can reject
   them (a browser must never see 429 on OPTIONS).
4. ``RateLimitMiddleware`` - sheds load closest to the work.

Everything else (DI, exception mapping, routers) is registered explicitly so
``create_app(settings, container=...)`` can spin up a fully isolated instance
for tests in milliseconds.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.dependencies.container import Container
from api.middleware import (
    RateLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
    register_exception_handlers,
)
from api.routes import api_router
from api.routes.ws import router as ws_router
from core.config import Settings, get_settings
from core.logging import setup_logging

_API_DESCRIPTION = """
Enterprise-grade **multi-document question answering** over uploaded PDF/DOCX files.

* `POST /api/upload` - ingest documents (parse -> chunk -> embed -> index)
* `POST /api/chat` - grounded answer with citations
* `POST /api/chat/stream` - same, streamed over Server-Sent Events
* `GET /api/documents`, `GET /api/documents/{id}/chunks`, `DELETE /api/documents/{id}`
* `GET/POST /api/sessions`, `GET /api/sessions/{id}/messages`, `DELETE /api/sessions/{id}`
* `GET /api/stats`, `DELETE /api/admin/collection`, `GET /api/jobs/{job_id}` (admin)
* `WS /ws/jobs` - live ingestion progress
* `GET /api/health`, `GET /api/metrics`

Authentication: send `X-API-Key` when `API_KEY` is configured; admin routes
require `X-Admin-Key`.
"""


def create_app(
    settings: Settings | None = None,
    container: Container | None = None,
) -> FastAPI:
    """Build the ASGI application (pure - safe to call in tests)."""
    settings = settings or get_settings()
    setup_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)
    app_container = container or Container(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await app_container.startup()
        try:
            yield
        finally:
            await app_container.shutdown()

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description=_API_DESCRIPTION,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.container = app_container
    app.state.started_at = time.time()

    # Order matters: see module docstring (last added = outermost).
    app.add_middleware(RateLimitMiddleware, settings=settings)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-RateLimit-Limit", "X-RateLimit-Remaining"],
    )
    app.add_middleware(SecurityHeadersMiddleware, production=settings.is_production)
    app.add_middleware(RequestContextMiddleware)

    register_exception_handlers(app)

    app.include_router(api_router)
    app.include_router(ws_router)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {
            "name": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "docs": "/api/docs",
            "health": "/api/health",
        }

    return app
