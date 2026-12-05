"""Global pytest fixtures: isolated settings, container and ASGI client.

Test topology
-------------
Every test gets a *fresh* ``Container`` wired with in-memory fakes
(FakeEmbedder / FakeLLM / FakeVectorStore) on top of a real SQLite database
and the real FastAPI app. That means the full request pipeline - middleware,
validation, DI, services, ORM, chunking, prompts - runs for real, with only
the paid/networked boundaries (OpenAI, Qdrant) substituted.
"""

from __future__ import annotations

import pathlib
import sys
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

# Make `src` importable regardless of how pytest was invoked.
_SRC = str(pathlib.Path(__file__).resolve().parents[1])
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from api.app import create_app  # noqa: E402
from api.dependencies.container import Container  # noqa: E402
from core.config import Settings  # noqa: E402
from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore  # noqa: E402


def _base_settings() -> dict[str, Any]:
    return {
        "ENVIRONMENT": "test",
        "LOG_LEVEL": "WARNING",
        "LOG_FORMAT": "text",
        # Fresh in-memory DB per container (StaticPool => shared connection).
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "DATABASE_ECHO": False,
        # Never talk to real services in tests.
        "OPENAI_API_KEY": "test-key",
        "QDRANT_URL": "http://qdrant.invalid:6333",
        # Off by default so tests do not trip each other; dedicated tests
        # re-enable with explicit limits.
        "RATE_LIMIT_ENABLED": False,
        "API_KEY": None,
        # Admin routes are fail-closed; tests pass X-Admin-Key explicitly.
        "ADMIN_API_KEY": "test-admin-key",
        # Deterministic + slightly relaxed so hash-embedding fixtures can
        # demonstrate both sides of the threshold (unit tests pin 0.75).
        "SCORE_THRESHOLD": 0.35,
        "ENABLE_QUERY_REWRITE": True,
        "ENABLE_VERIFICATION_RETRY": True,
        "MAX_RETRIES": 0,
    }


@pytest.fixture
def make_settings() -> Callable[..., Settings]:
    """Factory for isolated ``Settings`` objects (overrides merged in)."""
    cache: list[Settings] = []

    def _make(**overrides: Any) -> Settings:
        payload = _base_settings()
        payload.update(overrides)
        settings = Settings(**payload)
        cache.append(settings)
        return settings

    return _make


@pytest.fixture
def make_container(make_settings: Callable[..., Settings]) -> Callable[..., Container]:
    """Factory for containers with all paid/networked adapters faked."""

    def _make(settings: Settings | None = None, **overrides: Any) -> Container:
        container = Container(settings or make_settings(**overrides))
        container.replace(
            embedder=FakeEmbedder(),
            llm=FakeLLM(),
            vector_store=FakeVectorStore(),
        )
        return container

    return _make


@pytest.fixture
def container(make_container: Callable[..., Container]) -> Container:
    return make_container()


@pytest.fixture
def client(container: Container):
    """Lifespan-aware ASGI test client (startup/shutdown run)."""
    app = create_app(container.settings, container=container)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def make_client(make_container: Callable[..., Container]) -> Callable[..., TestClient]:
    """Factory for clients with custom settings (auth, rate limits, ...)."""
    from contextlib import contextmanager

    @contextmanager
    def _make(**overrides: Any) -> Any:
        container = make_container(**overrides)
        app = create_app(container.settings, container=container)
        with TestClient(app) as test_client:
            yield test_client

    return _make
