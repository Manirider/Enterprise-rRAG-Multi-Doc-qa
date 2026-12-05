"""End-to-end: upload -> retrieve -> answer -> follow-up -> out-of-scope.

Runs the complete HTTP stack (middleware, validation, DI, ORM/SQLite, chunking,
prompt assembly) with fakes only at the paid boundaries (OpenAI, Qdrant).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.helpers.factories import build_docx, build_pdf, sample_report_pages

pytestmark = [pytest.mark.e2e]


def _upload(client: TestClient, files: list[tuple[str, str, bytes]]) -> dict[str, Any]:
    response = client.post(
        "/api/upload",
        files=[("files", (name, data, mime)) for name, data, mime in files],
    )
    assert response.status_code == 200, response.text
    return response.json()


def _chat(client: TestClient, query: str, session_id: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"query": query}
    if session_id:
        payload["session_id"] = session_id
    response = client.post("/api/chat", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _answer_calls(llm: Any) -> list[dict[str, Any]]:
    return [c for c in llm.calls if (c["metadata"] or {}).get("purpose") == "answer"]


class TestDocumentQuestionAnswering:
    def test_full_journey(self, client: TestClient) -> None:
        # --- 1. ingest two documents (one PDF, one DOCX) -----------------
        upload = _upload(
            client,
            [
                ("annual_report.pdf", build_pdf(sample_report_pages()), "application/pdf"),
                (
                    "hr_policy.docx",
                    build_docx(
                        [
                            "Remote Work Policy",
                            "Employees may work remotely up to three days per week.",
                            "Expense Limits",
                            "Meal expenses are capped at 45 dollars per day.",
                        ]
                    ),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            ],
        )
        assert upload["success"] is True
        assert upload["documents_processed"] == 2
        assert {d["file_type"] for d in upload["documents"]} == {"pdf", "docx"}

        # --- 2. documents are listed with chunk metadata ------------------
        listing = client.get("/api/documents").json()["documents"]
        assert len(listing) == 2
        report = next(d for d in listing if d["filename"] == "annual_report.pdf")
        assert report["status"] == "ready"
        assert report["chunk_count"] >= 1
        assert report["page_count"] == 3

        # --- 3. grounded question -> answer + citations --------------------
        answer = _chat(client, "What was total revenue in 2023?")
        assert answer["context_found"] is True
        assert answer["answer"] != "I could not find an answer in the provided documents."
        assert answer["citations"], "grounded answers must carry citations"
        citation = answer["citations"][0]
        assert citation["document_name"] == "annual_report.pdf"
        assert citation["page_number"] in (1, 2, 3)
        assert citation["chunk_id"]
        assert answer["verification"]["passed"] is True
        assert answer["usage"]["total_tokens"] > 0
        assert answer["latency_ms"] >= 0
        session_id = answer["session_id"]

        # --- 4. follow-up question reuses the session ----------------------
        follow_up = _chat(client, "How about 2024?", session_id=session_id)
        assert follow_up["session_id"] == session_id
        assert follow_up["context_found"] is True

        # --- 5. out-of-scope question: fallback WITHOUT an LLM call -------
        llm = client.app.state.container.llm
        before = len(_answer_calls(llm))
        off_topic = _chat(
            client,
            "What is the airspeed velocity of a swallow?",
            session_id=session_id,
        )
        assert off_topic["context_found"] is False
        assert (
            off_topic["answer"]
            == "I could not find an answer in the provided documents."
        )
        assert off_topic["citations"] == []
        assert len(_answer_calls(llm)) == before, "LLM must not be called without evidence"

        # --- 6. history is persisted for the session -----------------------
        messages = client.get(f"/api/sessions/{session_id}/messages").json()["messages"]
        roles = [m["role"] for m in messages]
        assert roles == ["user", "assistant", "user", "assistant", "user", "assistant"]
        assistant_turn = messages[1]
        assert assistant_turn["citations"], "citations must be persisted"
        assert assistant_turn["citations"][0]["document_name"] == "annual_report.pdf"

    def test_upload_rejects_bad_files_before_processing(self, client: TestClient) -> None:
        response = client.post(
            "/api/upload",
            files=[("files", ("malware.exe", b"MZ\x90\x00", "application/octet-stream"))],
        )
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "UPLOAD_VALIDATION_FAILED"
        assert body["details"]["failures"][0]["filename"] == "malware.exe"
        assert client.get("/api/documents").json()["documents"] == []

    def test_upload_rejects_pdf_disguised_as_text(self, client: TestClient) -> None:
        response = client.post(
            "/api/upload",
            files=[("files", ("fake.pdf", b"this is not a pdf at all", "application/pdf"))],
        )
        assert response.status_code == 422
        assert response.json()["details"]["failures"][0]["code"] == "INVALID_PDF"

    def test_duplicate_upload_is_deduplicated(self, client: TestClient) -> None:
        payload = build_pdf(sample_report_pages())
        first = _upload(client, [("report.pdf", payload, "application/pdf")])
        second = _upload(client, [("report.pdf", payload, "application/pdf")])
        assert first["documents_processed"] == 1
        assert second["documents_processed"] == 1
        assert len(client.get("/api/documents").json()["documents"]) == 1

    def test_delete_document_removes_chunks_and_vectors(self, client: TestClient) -> None:
        _upload(client, [("report.pdf", build_pdf(sample_report_pages()), "application/pdf")])
        document = client.get("/api/documents").json()["documents"][0]
        chunks = client.get(f"/api/documents/{document['id']}/chunks").json()["chunks"]
        assert chunks and chunks[0]["text"]

        response = client.delete(f"/api/documents/{document['id']}")
        assert response.status_code == 200
        assert response.json()["deleted_vectors"] >= 1
        assert client.get("/api/documents").json()["documents"] == []
        assert client.get(f"/api/documents/{document['id']}").status_code == 404

        # after deletion the same content is no longer retrievable
        answer = _chat(client, "What was total revenue in 2023?")
        assert answer["context_found"] is False

    def test_empty_query_is_rejected(self, client: TestClient) -> None:
        response = client.post("/api/chat", json={"query": "   "})
        assert response.status_code == 422
        assert response.json()["code"] in {"VALIDATION_ERROR", "EMPTY_QUERY"}

    def test_unknown_session_returns_404(self, client: TestClient) -> None:
        import uuid

        response = client.post(
            "/api/chat", json={"query": "hello", "session_id": str(uuid.uuid4())}
        )
        assert response.status_code == 404
        assert response.json()["code"] == "NOT_FOUND"


def _read_sse(response: Any) -> str:
    """Collect the raw SSE transcript (blank line separators preserved)."""
    return b"".join(response.iter_bytes()).decode("utf-8")


class TestStreamingChat:
    def test_stream_emits_meta_deltas_citations_done(self, client: TestClient) -> None:
        _upload(client, [("report.pdf", build_pdf(sample_report_pages()), "application/pdf")])

        with client.stream(
            "POST", "/api/chat/stream", json={"query": "What was total revenue in 2023?"}
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            raw = _read_sse(response)

        events = _parse_sse(raw)
        names = [e["event"] for e in events]
        assert names[0] == "meta"
        assert names[-1] == "done"
        assert "delta" in names
        assert "citations" in names

        meta = next(e for e in events if e["event"] == "meta")
        assert meta["data"]["context_found"] is True
        assert meta["data"]["session_id"]

        answer_text = "".join(
            e["data"]["text"] for e in events if e["event"] == "delta"
        )
        assert answer_text, "stream must emit answer fragments"
        assert not answer_text.lstrip().startswith("{"), "client must never see raw JSON"

        done = next(e for e in events if e["event"] == "done")
        assert done["data"]["usage"]["total_tokens"] >= 0
        assert done["data"]["verification"]["passed"] is True

    def test_stream_below_threshold_returns_fallback(self, client: TestClient) -> None:
        with client.stream(
            "POST", "/api/chat/stream", json={"query": "purple elephant quantum zebra"}
        ) as response:
            raw = _read_sse(response)
        events = _parse_sse(raw)
        answer_text = "".join(
            e["data"]["text"] for e in events if e["event"] == "delta"
        )
        assert answer_text == "I could not find an answer in the provided documents."
        done = next(e for e in events if e["event"] == "done")
        assert done["data"]["context_found"] is False


def _parse_sse(raw: str) -> list[dict[str, Any]]:
    """Parse an SSE transcript into ``[{event, data}]`` frames."""
    frames: list[dict[str, Any]] = []
    for block in raw.split("\n\n"):
        block = block.strip("\n")
        if not block:
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event: "):
                event_name = line[len("event: ") :].strip()
            elif line.startswith("data: "):
                data_lines.append(line[len("data: ") :])
        if data_lines:
            frames.append({"event": event_name, "data": json.loads("\n".join(data_lines))})
    return frames
