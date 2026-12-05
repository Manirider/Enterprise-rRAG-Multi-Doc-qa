"""WebSocket /ws/jobs endpoint tests (real ASGI websocket through TestClient)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api.app import create_app
from api.dependencies.container import Container
from core.config import Settings
from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore

pytestmark = pytest.mark.e2e


def _make_app(**overrides):
    payload: dict = {
        "ENVIRONMENT": "test",
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "OPENAI_API_KEY": "test-key",
        "QDRANT_URL": "http://qdrant.invalid:6333",
        "RATE_LIMIT_ENABLED": False,
        "ADMIN_API_KEY": "test-admin-key",
    }
    payload.update(overrides)
    settings = Settings(**payload)
    container = Container(settings)
    container.replace(
        embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=FakeVectorStore()
    )
    return create_app(settings, container=container), container


class TestJobWebSocket:
    @staticmethod
    def _publish(client: TestClient, container: Container, event: dict) -> None:
        """Fire an event on the app's event loop from the sync test thread."""
        client.portal.call(container.jobs.events.publish, event)  # type: ignore[attr-defined]

    def test_receives_job_events(self) -> None:
        app, container = _make_app()
        with TestClient(app) as client, client.websocket_connect("/ws/jobs") as socket:
            # Publish a job event from "the server side".
            self._publish(
                client,
                container,
                {"type": "job.progress", "job_id": "j1", "processed": 1, "total": 2},
            )
            event = json.loads(socket.receive_text())
            assert event["type"] == "job.progress"
            assert event["job_id"] == "j1"

            self._publish(
                client,
                container,
                {"type": "job.completed", "job_id": "j1", "processed": 2},
            )
            done = json.loads(socket.receive_text())
            assert done["type"] == "job.completed"

    def test_disconnect_unsubscribes(self) -> None:
        app, container = _make_app()
        assert container.jobs.events.subscriber_count == 0
        with TestClient(app) as client, client.websocket_connect("/ws/jobs") as socket:
            assert container.jobs.events.subscriber_count == 1
            self._publish(client, container, {"type": "ping"})
            assert json.loads(socket.receive_text())["type"] == "ping"
        # After the contexts exit the socket is closed and unsubscribed.
        assert container.jobs.events.subscriber_count == 0

    def test_rejected_without_api_key(self) -> None:
        app, _container = _make_app(API_KEY="secret-key")
        with (
            TestClient(app) as client,
            pytest.raises(WebSocketDisconnect) as exc,
            client.websocket_connect("/ws/jobs") as socket,
        ):
            socket.receive_text()
        assert exc.value.code == 4401  # documented auth-failure close code

    def test_accepted_with_api_key_query_param(self) -> None:
        app, container = _make_app(API_KEY="secret-key")
        with TestClient(app) as client, client.websocket_connect(
            "/ws/jobs?api_key=secret-key"
        ) as socket:
            self._publish(client, container, {"type": "ping"})
            assert json.loads(socket.receive_text())["type"] == "ping"

    def test_rejected_with_wrong_api_key(self) -> None:
        app, _container = _make_app(API_KEY="secret-key")
        with (
            TestClient(app) as client,
            pytest.raises(WebSocketDisconnect) as exc,
            client.websocket_connect("/ws/jobs?api_key=wrong") as socket,
        ):
            socket.receive_text()
        assert exc.value.code == 4401
