"""Ingestion pipeline integration tests (real parsers + chunker, fake I/O).

The pipeline is the heart of the upload use case, so these tests pin its
failure semantics: dedup, stage-tagged errors, document status transitions and
the order in which vectors/rows are written.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.config import Settings
from core.exceptions import (
    EmbeddingError,
    EmptyDocumentError,
    IngestionError,
    UnsupportedFileTypeError,
    ValidationError,
)
from domain.entities.document import DocumentStatus
from domain.interfaces.repositories import DocumentRepository
from repositories.document_repository import InMemoryDocumentRepository
from services.chunking.factory import create_chunker
from services.ingestion.pipeline import IngestionPipeline, IngestionResult
from services.ingestion.validators import IngestionInput, validate_files
from tests.helpers.factories import build_docx, build_pdf, sample_report_pages
from tests.helpers.fakes import FakeEmbedder, FakeVectorStore

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    return Settings(
        ENVIRONMENT="test",
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        OPENAI_API_KEY="test-key",
        QDRANT_URL="http://qdrant.invalid:6333",
        SCORE_THRESHOLD=0.35,
    )


@pytest.fixture
def documents() -> InMemoryDocumentRepository:
    return InMemoryDocumentRepository()


@pytest.fixture
def store() -> FakeVectorStore:
    return FakeVectorStore()


class ExplodingEmbedder(FakeEmbedder):
    """Embedder that always fails (simulates an OpenAI outage)."""

    async def embed_texts(self, texts: Any) -> list[list[float]]:  # type: ignore[override]
        raise EmbeddingError("embedding api down")


def _pipeline(
    settings: Settings,
    documents: DocumentRepository,
    store: FakeVectorStore,
    embedder: FakeEmbedder | None = None,
) -> IngestionPipeline:
    return IngestionPipeline(
        settings,
        chunker=create_chunker(settings, embedder or FakeEmbedder()),
        embedder=embedder or FakeEmbedder(),
        vector_store=store,
        documents=documents,
    )


def _input(name: str = "report.pdf", data: bytes | None = None) -> IngestionInput:
    payload = data if data is not None else build_pdf(sample_report_pages())
    return IngestionInput(
        filename=name,
        content_type="application/pdf",
        data=payload,
        extension="pdf",
    )


class TestHappyPath:
    async def test_ingest_end_to_end(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        result = await pipeline.ingest(_input())

        assert isinstance(result, IngestionResult)
        assert result.duplicate is False
        assert result.chunks > 0
        assert result.duration_ms >= 0
        assert result.document.status == DocumentStatus.READY
        assert result.document.page_count == 3  # three-page PDF
        assert result.document.chunk_count == result.chunks

        # Vectors written and rows persisted.
        assert await store.count_document(result.document.id) == result.chunks
        chunks = await documents.list_chunks(result.document.id)
        assert len(chunks) == result.chunks
        # Page provenance survives chunking (citation foundation).
        assert all(c.page_number >= 1 for c in chunks)

    async def test_progress_reports_every_stage(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        stages: list[str] = []
        await pipeline.ingest(_input(), progress=stages.append)
        assert stages == [
            "parsing",
            "chunking",
            "embedding",
            "indexing",
            "persisting",
            "completed",
        ]

    async def test_docx_ingestion(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        data = build_docx(["Page one text", "Page two text"], page_break_before=[1])
        result = await pipeline.ingest(
            IngestionInput(
                filename="notes.docx",
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                data=data,
                extension="docx",
            )
        )
        assert result.document.page_count == 2
        assert result.chunks >= 1

    async def test_ingest_many_processes_sequentially(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        items = [
            _input("a.pdf", build_pdf(["alpha page"])),
            _input("b.pdf", build_pdf(["beta page"])),
        ]
        results = await pipeline.ingest_many(items)
        assert len(results) == 2
        assert all(r.document.status == DocumentStatus.READY for r in results)
        assert await documents.count() == 2


class TestDeduplication:
    async def test_identical_upload_is_deduplicated(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        first = await pipeline.ingest(_input())
        upserts_before = store.stats.get("upserted", 0)

        second = await pipeline.ingest(_input())
        assert second.duplicate is True
        assert second.document.id == first.document.id
        assert second.chunks == first.chunks
        # No second embedding/upsert round-trip.
        assert store.stats.get("upserted", 0) == upserts_before
        assert await documents.count() == 1

    async def test_stale_vectors_trigger_reingest(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        first = await pipeline.ingest(_input())

        # Simulate a crashed run: vectors missing while the row says ready.
        await store.delete_document(first.document.id)

        repaired = await pipeline.ingest(_input())
        assert repaired.duplicate is False  # treated as a repair, not a dup
        assert await store.count_document(first.document.id) == repaired.chunks

    async def test_vector_store_error_during_dedup_check_falls_through(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        first = await pipeline.ingest(_input())

        # count_document blows up -> dedup must not claim "duplicate"; it
        # re-ingests instead (safe: point ids are deterministic).
        async def _boom(document_id: Any) -> int:
            from core.exceptions import VectorStoreError

            raise VectorStoreError("qdrant unreachable")

        store.count_document = _boom  # type: ignore[method-assign]
        repaired = await pipeline.ingest(_input())
        assert repaired.duplicate is False
        assert repaired.document.id == first.document.id

    async def test_reingest_clears_stale_points_first(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        first = await pipeline.ingest(_input())
        # Force the repair branch by passing the existing document explicitly.
        existing = await documents.get_by_id(first.document.id)
        assert existing is not None
        await pipeline.ingest(_input(), document=existing)
        # FakeVectorStore.delete_document was invoked for the repair.
        assert store.stats.get("deleted", 0) >= 1


class TestFailures:
    async def test_unsupported_extension_rejected(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        item = IngestionInput(
            filename="malware.exe",
            content_type="application/octet-stream",
            data=b"MZ",
            extension="exe",
        )
        with pytest.raises(UnsupportedFileTypeError):
            await pipeline.ingest(item)
        assert await documents.count() == 0

    async def test_empty_document_rejected_before_any_row_is_written(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        pipeline = _pipeline(settings, documents, store)
        # A PDF with no extractable text at all: parsing fails before the
        # document row exists, so nothing is left behind to clean up.
        item = IngestionInput(
            filename="blank.pdf",
            content_type="application/pdf",
            data=build_pdf([" "]),
            extension="pdf",
        )
        with pytest.raises((EmptyDocumentError, IngestionError)):
            await pipeline.ingest(item)
        assert await documents.count() == 0
        assert await store.count() == 0

    async def test_embedding_failure_marks_document_failed(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        embedder = ExplodingEmbedder()
        pipeline = IngestionPipeline(
            settings,
            chunker=create_chunker(settings, embedder),
            embedder=embedder,
            vector_store=store,
            documents=documents,
        )
        with pytest.raises(EmbeddingError):
            await pipeline.ingest(_input())
        listed = await documents.list()
        assert listed[0].status == DocumentStatus.FAILED
        # Nothing indexed on failure.
        assert await store.count_document(listed[0].id) == 0

    async def test_chunker_returning_nothing_is_empty_document(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        class EmptyChunker:
            name = "empty"

            async def split(self, segments: Any) -> list[Any]:
                return []

        pipeline = IngestionPipeline(
            settings,
            chunker=EmptyChunker(),
            embedder=FakeEmbedder(),
            vector_store=store,
            documents=documents,
        )
        with pytest.raises(EmptyDocumentError):
            await pipeline.ingest(_input())
        listed = await documents.list()
        assert listed[0].status == DocumentStatus.FAILED

    async def test_failure_status_write_never_masks_root_cause(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        # Repository that cannot persist the failure row.
        class BrokenRepo(InMemoryDocumentRepository):
            async def update(self, document: Any) -> Any:
                raise RuntimeError("db gone")

        repo = BrokenRepo()
        embedder = ExplodingEmbedder()
        pipeline = IngestionPipeline(
            settings,
            chunker=create_chunker(settings, embedder),
            embedder=embedder,
            vector_store=store,
            documents=repo,
        )
        # The original typed error still surfaces (not the update failure).
        with pytest.raises(EmbeddingError):
            await pipeline.ingest(_input())

    async def test_unexpected_exception_is_wrapped_with_stage(
        self, settings: Settings, documents: InMemoryDocumentRepository, store: FakeVectorStore
    ) -> None:
        class RaisingChunker:
            name = "raising"

            async def split(self, segments: Any) -> list[Any]:
                raise ValueError("chunker exploded")

        pipeline = IngestionPipeline(
            settings,
            chunker=RaisingChunker(),
            embedder=FakeEmbedder(),
            vector_store=store,
            documents=documents,
        )
        with pytest.raises(IngestionError) as exc:
            await pipeline.ingest(_input())
        assert exc.value.details["stage"] == "chunking"
        assert "chunker exploded" in str(exc.value)


class TestValidation:
    def test_validate_files_accepts_pdf(self, settings: Settings) -> None:
        items = validate_files(
            [("report.pdf", "application/pdf", build_pdf(sample_report_pages()))],
            settings,
        )
        assert len(items) == 1
        assert items[0].extension == "pdf"

    def test_empty_batch_rejected(self, settings: Settings) -> None:
        with pytest.raises(ValidationError) as exc:
            validate_files([], settings)
        assert exc.value.code == "NO_FILES"

    def test_too_many_files_rejected(self, settings: Settings) -> None:
        files = [(f"f{i}.pdf", "application/pdf", b"%PDF-1.4") for i in range(99)]
        with pytest.raises(ValidationError) as exc:
            validate_files(files, settings)
        assert exc.value.code == "TOO_MANY_FILES"

    def test_single_bad_file_reports_per_file_failure(self, settings: Settings) -> None:
        files = [
            ("ok.pdf", "application/pdf", build_pdf(["fine"])),
            ("bad.txt", "text/plain", b"not a document"),
        ]
        with pytest.raises(ValidationError) as exc:
            validate_files(files, settings)
        failures = exc.value.details["failures"]
        assert len(failures) == 1
        assert failures[0]["filename"] == "bad.txt"
        assert failures[0]["code"] in {"UNSUPPORTED_FILE_TYPE", "FILE_INVALID"}

    def test_oversized_file_rejected(self, settings: Settings) -> None:
        settings = settings.model_copy(update={"MAX_FILE_SIZE_MB": 1})
        huge = b"%PDF-1.4" + b"0" * (2 * 1024 * 1024)
        with pytest.raises(ValidationError) as exc:
            validate_files([("big.pdf", "application/pdf", huge)], settings)
        assert exc.value.details["failures"][0]["code"] == "FILE_TOO_LARGE"
