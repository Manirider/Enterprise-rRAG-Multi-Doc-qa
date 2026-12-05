"""Qdrant vector store adapter tests with a stubbed AsyncQdrantClient.

The stub records calls and returns canned responses, so these tests verify our
side of the contract: deterministic point ids, batched upserts, filter
construction, payload round-trips and error wrapping.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from core.exceptions import VectorStoreError
from database.qdrant import QdrantVectorStore
from domain.entities.chunk import TextChunk

pytestmark = pytest.mark.integration


def _chunk(text: str = "chunk text", *, index: int = 0) -> TextChunk:
    doc_id = uuid4()
    return TextChunk(
        id=TextChunk.build_id(doc_id, index),
        document_id=doc_id,
        filename="report.pdf",
        text=text,
        chunk_index=index,
        page_number=2,
        start_page=2,
        end_page=3,
        upload_date=datetime.now(UTC),
        token_count=5,
        char_start=0,
        char_end=len(text),
        metadata={"strategy": "recursive"},
    )


class FakeQdrantClient:
    """Records every call; behaviour scripted via constructor flags."""

    def __init__(
        self,
        *,
        exists: bool = True,
        search_points: list[Any] | None = None,
        fail_on: set[str] | None = None,
    ) -> None:
        self.exists = exists
        self.search_points = search_points or []
        self.fail_on = fail_on or set()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.created_collections: list[str] = []
        self.upserted: list[Any] = []
        self.deleted: list[Any] = []
        self.closed = False

    def _record(self, op: str, **kwargs: Any) -> None:
        self.calls.append((op, kwargs))
        if op in self.fail_on:
            raise RuntimeError(f"stubbed failure in {op}")

    def _names(self) -> list[str]:
        return [name for name, _ in self.calls]

    async def collection_exists(self, name: str) -> bool:
        self._record("collection_exists", name=name)
        return self.exists

    async def create_collection(self, **kwargs: Any) -> bool:
        self._record("create_collection", **kwargs)
        self.created_collections.append(kwargs["collection_name"])
        self.exists = True
        return True

    async def create_payload_index(self, **kwargs: Any) -> Any:
        self._record("create_payload_index", **kwargs)
        return SimpleNamespace(status="completed")

    async def upsert(self, **kwargs: Any) -> Any:
        self._record("upsert", **kwargs)
        self.upserted.extend(kwargs["points"])
        return SimpleNamespace(status="completed")

    async def query_points(self, **kwargs: Any) -> Any:
        self._record("query_points", **kwargs)
        return SimpleNamespace(points=self.search_points)

    async def count(self, **kwargs: Any) -> Any:
        self._record("count", **kwargs)
        if "count_filter" in kwargs:
            return SimpleNamespace(count=2)
        return SimpleNamespace(count=5)

    async def delete(self, **kwargs: Any) -> Any:
        self._record("delete", **kwargs)
        self.deleted.append(kwargs)
        return SimpleNamespace(status="completed")

    async def scroll(self, **kwargs: Any) -> Any:
        self._record("scroll", **kwargs)
        if kwargs.get("offset") is None:
            return [SimpleNamespace(id=1), SimpleNamespace(id=2)], "next-cursor"
        return [], None

    async def delete_collection(self, name: str) -> bool:
        self._record("delete_collection", name=name)
        self.exists = False
        return True

    async def close(self) -> None:
        self.closed = True


def _store(fake: FakeQdrantClient, **kwargs: Any) -> QdrantVectorStore:
    store = QdrantVectorStore(
        "http://qdrant.invalid:6333",
        collection=kwargs.pop("collection", "test_collection"),
        dimension=kwargs.pop("dimension", 4),
        **kwargs,
    )
    store._client = fake  # inject the stub (constructor builds a real client)
    return store


class TestEnsureCollection:
    async def test_creates_when_missing(self) -> None:
        fake = FakeQdrantClient(exists=False)
        await _store(fake).ensure_collection()
        assert fake.created_collections == ["test_collection"]
        assert "create_collection" in fake._names()

    async def test_skips_create_when_present(self) -> None:
        fake = FakeQdrantClient(exists=True)
        await _store(fake).ensure_collection()
        assert fake.created_collections == []

    async def test_payload_indexes_always_created(self) -> None:
        fake = FakeQdrantClient()
        await _store(fake).ensure_collection()
        indexed = [
            kwargs["field_name"]
            for name, kwargs in fake.calls
            if name == "create_payload_index"
        ]
        assert indexed == ["document_id", "filename"]

    async def test_failure_wrapped(self) -> None:
        fake = FakeQdrantClient(fail_on={"collection_exists"})
        with pytest.raises(VectorStoreError):
            await _store(fake).ensure_collection()


class TestUpsert:
    async def test_returns_written_count(self) -> None:
        fake = FakeQdrantClient()
        store = _store(fake)
        chunks = [_chunk("a"), _chunk("b", index=1)]
        written = await store.upsert(chunks, [[0.1, 0.2], [0.3, 0.4]])
        assert written == 2
        assert len(fake.upserted) == 2

    async def test_point_ids_are_deterministic(self) -> None:
        fake = FakeQdrantClient()
        store = _store(fake)
        chunk = _chunk()
        await store.upsert([chunk], [[1.0]])
        await store.upsert([chunk], [[1.0]])  # same chunk again
        ids = [point.id for point in fake.upserted]
        assert len(ids) == 2
        assert ids[0] == ids[1]  # idempotent upsert

    async def test_payload_roundtrip(self) -> None:
        fake = FakeQdrantClient()
        chunk = _chunk("payload text")
        await _store(fake).upsert([chunk], [[1.0, 2.0]])
        payload = fake.upserted[0].payload
        assert payload["chunk_id"] == chunk.id
        assert payload["filename"] == "report.pdf"

    async def test_length_mismatch_rejected(self) -> None:
        store = _store(FakeQdrantClient())
        with pytest.raises(VectorStoreError):
            await store.upsert([_chunk()], [[1.0], [2.0]])

    async def test_empty_upsert_is_noop(self) -> None:
        fake = FakeQdrantClient()
        assert await _store(fake).upsert([], []) == 0
        assert fake.upserted == []

    async def test_large_input_batched(self) -> None:
        fake = FakeQdrantClient()
        chunks = [_chunk(f"t{i}", index=i) for i in range(300)]
        vectors = [[0.1]] * 300
        written = await _store(fake).upsert(chunks, vectors)
        assert written == 300
        upsert_calls = [n for n, _ in fake.calls if n == "upsert"]
        assert len(upsert_calls) == 2  # 256 + 44

    async def test_failure_wrapped(self) -> None:
        fake = FakeQdrantClient(fail_on={"upsert"})
        with pytest.raises(VectorStoreError):
            await _store(fake).upsert([_chunk()], [[1.0]])


class TestSearch:
    async def test_maps_points_to_scored_chunks(self) -> None:
        chunk = _chunk("found me")
        point = SimpleNamespace(
            payload=chunk.to_payload(), score=0.87
        )
        fake = FakeQdrantClient(search_points=[point])
        results = await _store(fake).search([0.1, 0.2], limit=3)
        assert len(results) == 1
        assert results[0].score == pytest.approx(0.87)
        assert results[0].chunk.text == "found me"

    async def test_skips_points_without_chunk_id(self) -> None:
        fake = FakeQdrantClient(
            search_points=[SimpleNamespace(payload={"other": 1}, score=0.5)]
        )
        assert await _store(fake).search([0.1]) == []

    async def test_document_filter_passed(self) -> None:
        fake = FakeQdrantClient()
        doc_id = uuid4()
        await _store(fake).search([0.1], document_ids=[doc_id])
        _, kwargs = fake.calls[-1]
        conditions = kwargs["query_filter"].must
        assert conditions[0].key == "document_id"
        assert str(doc_id) in str(conditions[0].match)

    async def test_extra_filters_passed(self) -> None:
        fake = FakeQdrantClient()
        await _store(fake).search([0.1], filters={"filename": "report.pdf"})
        _, kwargs = fake.calls[-1]
        keys = [c.key for c in kwargs["query_filter"].must]
        assert "filename" in keys

    async def test_no_filter_when_no_constraints(self) -> None:
        fake = FakeQdrantClient()
        await _store(fake).search([0.1])
        _, kwargs = fake.calls[-1]
        assert kwargs["query_filter"] is None

    async def test_threshold_forwarded(self) -> None:
        fake = FakeQdrantClient()
        await _store(fake).search([0.1], score_threshold=0.75, limit=7)
        _, kwargs = fake.calls[-1]
        assert kwargs["score_threshold"] == 0.75
        assert kwargs["limit"] == 7

    async def test_failure_wrapped(self) -> None:
        fake = FakeQdrantClient(fail_on={"query_points"})
        with pytest.raises(VectorStoreError):
            await _store(fake).search([0.1])


class TestMaintenance:
    async def test_delete_document_reports_count(self) -> None:
        fake = FakeQdrantClient()
        store = _store(fake)
        deleted = await store.delete_document(uuid4())
        assert deleted == 2  # stubbed count
        assert "delete" in fake._names()

    async def test_count_document_uses_filter(self) -> None:
        fake = FakeQdrantClient()
        assert await _store(fake).count_document(uuid4()) == 2
        _, kwargs = fake.calls[-1]
        assert kwargs["count_filter"].must[0].key == "document_id"

    async def test_count_collection(self) -> None:
        fake = FakeQdrantClient()
        assert await _store(fake).count() == 5

    async def test_delete_all_scrolls_then_deletes(self) -> None:
        fake = FakeQdrantClient()
        await _store(fake).delete_all()
        names = fake._names()
        assert names.count("scroll") == 2  # pages until offset is None
        assert "delete" in names

    async def test_reset_collection_recreates(self) -> None:
        fake = FakeQdrantClient(exists=True)
        await _store(fake).reset_collection()
        assert "delete_collection" in fake._names()
        assert fake.created_collections == ["test_collection"]

    async def test_reset_tolerates_missing_collection(self) -> None:
        async def _boom(name: str) -> bool:
            raise RuntimeError("not found")

        fake = FakeQdrantClient()
        fake.delete_collection = _boom  # type: ignore[method-assign]
        await _store(fake).reset_collection()  # must not raise

    async def test_healthcheck(self) -> None:
        assert await _store(FakeQdrantClient(exists=True)).healthcheck() is True
        assert await _store(FakeQdrantClient(exists=False)).healthcheck() is False

    async def test_healthcheck_false_on_error(self) -> None:
        fake = FakeQdrantClient(fail_on={"collection_exists"})
        assert await _store(fake).healthcheck() is False

    async def test_aclose(self) -> None:
        fake = FakeQdrantClient()
        await _store(fake).aclose()
        assert fake.closed is True

    async def test_delete_failure_wrapped(self) -> None:
        fake = FakeQdrantClient(fail_on={"count"})
        with pytest.raises(VectorStoreError):
            await _store(fake).delete_document(uuid4())
