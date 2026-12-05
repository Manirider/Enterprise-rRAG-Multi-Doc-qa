"""Debug: count persisted messages after three chat turns."""

from __future__ import annotations

import sys

sys.path.insert(0, "src")

from fastapi.testclient import TestClient

from api.app import create_app
from api.dependencies.container import Container
from core.config import Settings
from tests.helpers.factories import build_pdf, sample_report_pages
from tests.helpers.fakes import FakeEmbedder, FakeLLM, FakeVectorStore


def main() -> None:
    settings = Settings(
        ENVIRONMENT="test",
        LOG_LEVEL="WARNING",
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        OPENAI_API_KEY="test-key",
        QDRANT_URL="http://qdrant.invalid:6333",
        RATE_LIMIT_ENABLED=False,
        SCORE_THRESHOLD=0.35,
    )
    container = Container(settings)
    container.replace(embedder=FakeEmbedder(), llm=FakeLLM(), vector_store=FakeVectorStore())
    app = create_app(settings, container=container)
    with TestClient(app) as client:
        data = build_pdf(sample_report_pages())
        up = client.post("/api/upload", files=[("files", ("r.pdf", data, "application/pdf"))])
        print("upload:", up.status_code, up.json()["documents_processed"])

        a1 = client.post("/api/chat", json={"query": "What was total revenue in 2023?"})
        print("chat1:", a1.status_code)
        sid = a1.json()["session_id"]
        a2 = client.post(
            "/api/chat", json={"query": "How about 2024?", "session_id": sid}
        )
        print("chat2:", a2.status_code, a2.json().get("context_found"))
        a3 = client.post(
            "/api/chat", json={"query": "What is the airspeed velocity of a swallow?"}
        )
        print("chat3:", a3.status_code, a3.json().get("context_found"))

        msgs = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
        print("messages for session:", [(m["role"], m["content"][:40]) for m in msgs])
        sessions = client.get("/api/sessions").json()["sessions"]
        print("sessions:", [(s["id"][:8], s["message_count"]) for s in sessions])


main()
