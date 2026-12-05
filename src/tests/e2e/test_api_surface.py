"""API surface tests: auth, rate limiting, health/metrics, admin, jobs, errors.

Each concern gets a purpose-built client (fresh container + settings) so tests
never leak configuration into each other.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.helpers.factories import build_pdf, sample_report_pages

pytestmark = pytest.mark.e2e


def _pdf(name: str = "report.pdf") -> tuple[str, str, bytes]:
    return (name, build_pdf(sample_report_pages()), "application/pdf")


class TestAuthentication:
    def test_open_access_when_no_key_configured(self, client: TestClient) -> None:
        assert client.get("/api/documents").status_code == 200
        assert client.post("/api/chat", json={"query": "hi"}).status_code == 200

    def test_api_key_required_when_configured(self) -> None:

        from api.app import create_app
        from api.dependencies.container import Container
        from core.config import Settings
        from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore

        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            OPENAI_API_KEY="test-key",
            QDRANT_URL="http://qdrant.invalid:6333",
            API_KEY="secret-key",
            RATE_LIMIT_ENABLED=False,
        )
        container = Container(settings)
        container.replace(
            embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=FakeVectorStore()
        )
        app = create_app(settings, container=container)
        with TestClient(app) as guarded:
            assert guarded.get("/api/documents").status_code == 401
            assert (
                guarded.get("/api/documents", headers={"X-API-Key": "wrong"}).status_code
                == 401
            )
            ok = guarded.get("/api/documents", headers={"X-API-Key": "secret-key"})
            assert ok.status_code == 200

    def test_error_envelope_shape(self) -> None:

        from api.app import create_app
        from api.dependencies.container import Container
        from core.config import Settings
        from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore

        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            OPENAI_API_KEY="test-key",
            QDRANT_URL="http://qdrant.invalid:6333",
            API_KEY="k",
            RATE_LIMIT_ENABLED=False,
        )
        container = Container(settings)
        container.replace(
            embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=FakeVectorStore()
        )
        app = create_app(settings, container=container)
        with TestClient(app) as guarded:
            response = guarded.get("/api/documents")
            body = response.json()
            assert response.status_code == 401
            assert body["code"] in {"UNAUTHENTICATED", "AUTHENTICATION_FAILED"}
            assert body["detail"]
            assert body["request_id"]


class TestRateLimiting:
    def test_throttles_after_limit(self) -> None:

        from api.app import create_app
        from api.dependencies.container import Container
        from core.config import Settings
        from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore

        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            OPENAI_API_KEY="test-key",
            QDRANT_URL="http://qdrant.invalid:6333",
            RATE_LIMIT_ENABLED=True,
            RATE_LIMIT_REQUESTS=3,
            RATE_LIMIT_WINDOW_SECONDS=60,
        )
        container = Container(settings)
        container.replace(
            embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=FakeVectorStore()
        )
        app = create_app(settings, container=container)
        with TestClient(app) as limited:
            statuses = [
                limited.get("/api/documents").status_code for _ in range(5)
            ]
            assert statuses[:3] == [200, 200, 200]
            assert statuses[3:] == [429, 429]
            blocked = limited.get("/api/documents")
            assert blocked.status_code == 429
            assert blocked.headers.get("Retry-After")
            assert blocked.json()["code"] == "RATE_LIMITED"

    def test_health_never_throttled(self) -> None:

        from api.app import create_app
        from api.dependencies.container import Container
        from core.config import Settings
        from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore

        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            OPENAI_API_KEY="test-key",
            QDRANT_URL="http://qdrant.invalid:6333",
            RATE_LIMIT_ENABLED=True,
            RATE_LIMIT_REQUESTS=2,
        )
        container = Container(settings)
        container.replace(
            embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=FakeVectorStore()
        )
        app = create_app(settings, container=container)
        with TestClient(app) as probe:
            for _ in range(6):
                assert probe.get("/api/health").status_code in {200, 503}


class TestHealthAndMetrics:
    def test_health_returns_status_and_checks(self, client: TestClient) -> None:
        response = client.get("/api/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] in {"ok", "degraded"}
        assert set(body["checks"]) == {"postgres", "qdrant"}
        assert body["version"]

    def test_metrics_exposed_in_prometheus_format(self, client: TestClient) -> None:
        client.get("/api/documents")  # generate some traffic
        response = client.get("/api/metrics")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        text = response.text
        assert "# TYPE http_requests_total counter" in text
        assert "http_requests_total{" in text

    def test_request_id_echoed(self, client: TestClient) -> None:
        response = client.get("/api/health", headers={"X-Request-ID": "corr-123"})
        assert response.headers["X-Request-ID"] == "corr-123"

    def test_request_id_generated_when_absent(self, client: TestClient) -> None:
        response = client.get("/api/health")
        assert response.headers["X-Request-ID"]

    def test_security_headers(self, client: TestClient) -> None:
        response = client.get("/api/health")
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"


class TestAdminEndpoints:
    def test_stats_requires_admin_key(self, client: TestClient) -> None:
        # No header => 403; wrong header => 403; correct header => 200.
        assert client.get("/api/stats").status_code == 403
        wrong = client.get("/api/stats", headers={"X-Admin-Key": "nope"})
        assert wrong.status_code == 403
        ok = client.get("/api/stats", headers={"X-Admin-Key": "test-admin-key"})
        assert ok.status_code == 200
        body = ok.json()
        assert {"documents", "chunks", "sessions", "messages"} <= set(body)

    def test_stats_fail_closed_without_admin_key_configured(self) -> None:
        from api.app import create_app
        from api.dependencies.container import Container
        from core.config import Settings
        from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore

        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            OPENAI_API_KEY="test-key",
            QDRANT_URL="http://qdrant.invalid:6333",
            ADMIN_API_KEY=None,
            RATE_LIMIT_ENABLED=False,
        )
        container = Container(settings)
        container.replace(
            embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=FakeVectorStore()
        )
        app = create_app(settings, container=container)
        with TestClient(app) as open_admin:
            response = open_admin.get("/api/stats")
            assert response.status_code == 403
            assert response.json()["code"] == "ADMIN_DISABLED"

    def test_admin_disabled_without_key(self, client: TestClient) -> None:
        # Admin key configured but header missing => forbidden.
        response = client.delete("/api/admin/collection")
        assert response.status_code == 403
        assert response.json()["code"] == "FORBIDDEN"

    def test_reset_collection_with_admin_key(self) -> None:
        from api.app import create_app
        from api.dependencies.container import Container
        from core.config import Settings
        from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore

        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            OPENAI_API_KEY="test-key",
            QDRANT_URL="http://qdrant.invalid:6333",
            ADMIN_API_KEY="admin-secret",
            RATE_LIMIT_ENABLED=False,
        )
        container = Container(settings)
        fake_store = FakeVectorStore()
        container.replace(
            embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=fake_store
        )
        app = create_app(settings, container=container)
        with TestClient(app) as guarded:
            response = guarded.delete(
                "/api/admin/collection", headers={"X-Admin-Key": "admin-secret"}
            )
            assert response.status_code == 200
            assert response.json()["recreated"] is True
            assert fake_store.reset_calls == 1


class TestJobs:
    def test_unknown_job_returns_404(self, client: TestClient) -> None:
        response = client.get("/api/jobs/does-not-exist")
        assert response.status_code == 404
        assert response.json()["code"] == "NOT_FOUND"

    def test_background_upload_returns_job_id_and_completes(
        self, client: TestClient
    ) -> None:
        response = client.post(
            "/api/upload",
            params={"background": "true"},
            files=[("files", _pdf())],
        )
        assert response.status_code == 200
        body = response.json()
        assert body["job_id"]
        assert body["documents_processed"] == 0  # async: not done yet

        # Poll until finished (the job runs on the event loop).
        import time

        job_id = body["job_id"]
        deadline = time.time() + 10
        payload: dict[str, Any] = {}
        while time.time() < deadline:
            payload = client.get(f"/api/jobs/{job_id}").json()
            if payload["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert payload["status"] == "completed"
        assert payload["processed"] == 1
        assert payload["documents"][0]["filename"] == "report.pdf"

    def test_job_reported_in_stats(self, client: TestClient) -> None:
        client.post(
            "/api/upload", params={"background": "true"}, files=[("files", _pdf())]
        )
        stats = client.get(
            "/api/stats", headers={"X-Admin-Key": "test-admin-key"}
        ).json()
        assert stats["active_jobs"] >= 0


class TestSessionsRoutes:
    def test_full_session_lifecycle(self, client: TestClient) -> None:
        created = client.post("/api/sessions", json={"title": "Quarterly review"})
        assert created.status_code == 201
        session = created.json()["session"]
        assert session["title"] == "Quarterly review"

        listed = client.get("/api/sessions").json()["sessions"]
        assert any(s["id"] == session["id"] for s in listed)

        # Chat populates messages for this session.
        client.post("/api/upload", files=[("files", _pdf())])
        client.post(
            "/api/chat",
            json={"query": "What was total revenue in 2023?", "session_id": session["id"]},
        )
        messages = client.get(
            f"/api/sessions/{session['id']}/messages"
        ).json()["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert messages[0]["citations"] == []  # user turns carry no citations

        deleted = client.delete(f"/api/sessions/{session['id']}")
        assert deleted.status_code == 200
        assert deleted.json()["deleted_messages"] == 2
        assert client.get(f"/api/sessions/{session['id']}/messages").status_code == 404

    def test_delete_unknown_session_404(self, client: TestClient) -> None:
        import uuid

        response = client.delete(f"/api/sessions/{uuid.uuid4()}")
        assert response.status_code == 404

    def test_create_session_defaults_title(self, client: TestClient) -> None:
        session = client.post("/api/sessions", json={}).json()["session"]
        assert session["title"] == "New conversation"


class TestErrorHandling:
    def test_unknown_route_404(self, client: TestClient) -> None:
        response = client.get("/api/nope")
        assert response.status_code == 404

    def test_validation_error_shape(self, client: TestClient) -> None:
        response = client.post("/api/chat", json={"query": ""})
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "VALIDATION_ERROR"
        assert body["details"]["errors"]

    def test_openapi_schema_served(self, client: TestClient) -> None:
        response = client.get("/api/openapi.json")
        assert response.status_code == 200
        paths = response.json()["paths"]
        assert "/api/chat" in paths
        assert "/api/upload" in paths

    def test_docs_available(self, client: TestClient) -> None:
        assert client.get("/api/docs").status_code == 200
