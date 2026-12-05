"""API-key authentication dependencies.

Two independent keys:

* ``X-API-Key``     - protects regular API routes (when ``API_KEY`` is set).
* ``X-Admin-Key``   - protects collection-level / statistics endpoints.

Both comparisons are constant-time. When no key is configured the guard is
open (local development); in ``production`` the settings validator *forces*
keys to be configured, so "open in prod" cannot happen by accident.
"""

from __future__ import annotations

from fastapi import Request

from api.dependencies.access import get_container
from api.dependencies.container import Container
from core.exceptions import AuthenticationError, AuthorizationError
from core.security import constant_time_equals


def _provided(request: Request, header: str) -> str | None:
    value = request.headers.get(header)
    if value:
        return value
    # WebSocket clients cannot set headers on the upgrade request; the web UI
    # passes keys as query parameters for the socket connection only.
    return request.query_params.get(header.lower().replace("x-", "").replace("-", "_"))


async def require_api_key(request: Request) -> None:
    container: Container = get_container(request)
    settings = container.settings
    if not settings.auth_required:
        return
    supplied = _provided(request, "X-API-Key")
    if not supplied or not constant_time_equals(supplied, settings.API_KEY or ""):
        raise AuthenticationError("Missing or invalid API key")


async def require_admin_key(request: Request) -> None:
    container: Container = get_container(request)
    settings = container.settings
    expected = settings.ADMIN_API_KEY
    if not expected:
        # Admin key unset => admin API disabled (explicit fail-closed).
        raise AuthorizationError(
            "Admin API is disabled (ADMIN_API_KEY is not configured)",
            code="ADMIN_DISABLED",
        )
    supplied = _provided(request, "X-Admin-Key")
    if not supplied or not constant_time_equals(supplied, expected):
        raise AuthorizationError("Missing or invalid admin key")
