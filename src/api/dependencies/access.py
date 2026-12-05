"""Request-scoped access to the application container."""

from __future__ import annotations

from fastapi import Request, WebSocket

from api.dependencies.container import Container


def get_container(request: Request | WebSocket) -> Container:
    """Fetch the composition root from app state (single FastAPI dependency).

    Accepts a ``WebSocket`` too: the job socket is an ASGI endpoint that needs
    the same container (auth + event bus) over the identical lookup.
    """
    container: Container | None = getattr(request.app.state, "container", None)
    if container is None:  # pragma: no cover - misconfigured app
        raise RuntimeError("Application container is not initialised")
    return container
