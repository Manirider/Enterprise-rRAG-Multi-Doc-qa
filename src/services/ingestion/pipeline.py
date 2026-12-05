"""Ingestion pipeline: the upload use case in one orchestration path.

    validated file
      -> sha256 (dedup)            [idempotent re-upload]
      -> parse (page segments)     [stage: parsing]
      -> chunk (page-aware)        [stage: chunking]
      -> embed (batched)           [stage: embedding]
      -> vector upsert             [stage: indexing]
      -> relational persist        [stage: persisting]  (single transaction)

Failure semantics: whatever stage fails, the document row is marked
``failed`` with a short error, the metric is tagged with that stage, and the
original exception propagates to the API layer for a precise HTTP response.
Because vectors are written *before* the relational commit and point IDs are
deterministic, a crash mid-flight can always be repaired by re-uploading the
same file (the pipeline detects stale vectors and re-ingests).
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from core.config import Settings
from core.exceptions import AppError, EmptyDocumentError, LLMError
from core.logging import get_logger
from core.metrics import (
    CHUNKS_CREATED,
    INGESTED_DOCUMENTS,
    INGESTION_DURATION,
    INGESTION_FAILURES,
)
from core.tokens import count_tokens
from domain.entities.chunk import TextChunk
from domain.entities.document import Document, DocumentStatus
from domain.interfaces.embedder import Embedder
from domain.interfaces.repositories import DocumentRepository
from domain.interfaces.vector_store import VectorStore
from services.ingestion.parsers.registry import ParserRegistry, default_registry
from services.ingestion.validators import IngestionInput

logger = get_logger(__name__)

ProgressFn = Callable[[str], None]


@dataclass(slots=True)
class IngestionResult:
    """Outcome of ingesting exactly one file."""

    document: Document
    chunks: int
    duplicate: bool = False
    duration_ms: float = 0.0


class IngestionPipeline:
    """Application service orchestrating every ingestion stage."""

    def __init__(
        self,
        settings: Settings,
        *,
        parsers: ParserRegistry | None = None,
        chunker: object,
        embedder: Embedder,
        vector_store: VectorStore,
        documents: DocumentRepository,
    ) -> None:
        self._settings = settings
        self._parsers = parsers or default_registry()
        self._chunker = chunker
        self._embedder = embedder
        self._vector_store = vector_store
        self._documents = documents

    # ------------------------------------------------------------------
    async def ingest(
        self,
        item: IngestionInput,
        *,
        progress: ProgressFn | None = None,
        document: Document | None = None,
    ) -> IngestionResult:
        """Ingest one validated file end-to-end."""
        started = time.perf_counter()
        stage = "parsing"

        def report(new_stage: str) -> None:
            nonlocal stage
            stage = new_stage
            if progress is not None:
                progress(new_stage)

        try:
            checksum = hashlib.sha256(item.data).hexdigest()

            # --- deduplication / repair detection -------------------------
            existing = await self._documents.get_by_checksum(checksum)
            if existing is not None and document is None:
                if existing.status == DocumentStatus.READY and existing.chunk_count > 0:
                    try:
                        vector_count = await self._vector_store.count_document(existing.id)
                    except AppError:
                        vector_count = -1
                    if vector_count == existing.chunk_count:
                        logger.info(
                            "ingestion.deduplicated",
                            extra={"document_id": str(existing.id), "file": item.filename},
                        )
                        return IngestionResult(
                            document=existing,
                            chunks=existing.chunk_count,
                            duplicate=True,
                            duration_ms=(time.perf_counter() - started) * 1000,
                        )
                document = existing

            # --- parse ----------------------------------------------------
            report("parsing")
            parser = self._parsers.resolve(item.filename)
            segments = parser.parse(item.data, item.filename)
            page_count = len(segments)

            # --- document row lifecycle -----------------------------------
            if document is None:
                document = Document(
                    filename=item.filename,
                    file_type=item.extension,
                    size_bytes=len(item.data),
                    checksum=checksum,
                    status=DocumentStatus.PROCESSING,
                )
                await self._documents.add(document)
            else:
                document = document.mark_processing()
                await self._documents.update(document)

            # --- chunk ----------------------------------------------------
            report("chunking")
            drafts = await self._chunker.split(segments)  # type: ignore[attr-defined]
            if not drafts:
                raise EmptyDocumentError(
                    f"'{item.filename}' produced no text chunks after splitting."
                )

            upload_date = document.upload_date
            chunks = [
                TextChunk(
                    id=TextChunk.build_id(document.id, index),
                    document_id=document.id,
                    filename=document.filename,
                    text=draft.text,
                    chunk_index=index,
                    page_number=draft.page_number,
                    start_page=draft.start_page,
                    end_page=draft.end_page,
                    upload_date=upload_date,
                    token_count=count_tokens(draft.text),
                    char_start=draft.char_start,
                    char_end=draft.char_end,
                    metadata={
                        "strategy": getattr(self._chunker, "name", "unknown"),
                        "page_label": (
                            f"p.{draft.start_page}"
                            if draft.start_page == draft.end_page
                            else f"pp.{draft.start_page}-{draft.end_page}"
                        ),
                    },
                )
                for index, draft in enumerate(drafts)
            ]
            CHUNKS_CREATED.labels(strategy=getattr(self._chunker, "name", "unknown")).inc(
                len(chunks)
            )

            # --- embed ----------------------------------------------------
            report("embedding")
            vectors = await self._embedder.embed_texts([chunk.text for chunk in chunks])

            # --- index ----------------------------------------------------
            report("indexing")
            if existing is not None:
                # Re-ingest: clear stale points first (idempotent point ids
                # would otherwise mask removed/renumbered chunks).
                await self._vector_store.delete_document(document.id)
            await self._vector_store.upsert(chunks, vectors)

            # --- persist (single transaction) -----------------------------
            report("persisting")
            ready = document.mark_ready(chunk_count=len(chunks), page_count=page_count)
            stored = await self._documents.replace_chunks(ready, chunks)

            report("completed")
            duration_ms = (time.perf_counter() - started) * 1000
            INGESTED_DOCUMENTS.labels(file_type=item.extension).inc()
            INGESTION_DURATION.labels(file_type=item.extension).observe(duration_ms / 1000)
            logger.info(
                "ingestion.completed",
                extra={
                    "document_id": str(stored.id),
                    "file": item.filename,
                    "pages": page_count,
                    "chunks": len(chunks),
                    "duration_ms": round(duration_ms, 2),
                    "duplicate": False,
                },
            )
            return IngestionResult(
                document=stored, chunks=len(chunks), duration_ms=duration_ms
            )

        except Exception as exc:
            duration_ms = (time.perf_counter() - started) * 1000
            INGESTION_FAILURES.labels(stage=stage).inc()
            message = exc.message if isinstance(exc, AppError) else str(exc)
            logger.error(
                "ingestion.failed",
                extra={
                    "stage": stage,
                    "file": item.filename,
                    "duration_ms": round(duration_ms, 2),
                    "error": message[:300],
                },
                exc_info=True,
            )
            if document is not None:
                try:
                    await self._documents.update(document.mark_failed(message))
                except Exception:
                    logger.warning(
                        "ingestion.failed_status_write",
                        extra={"document_id": str(document.id)},
                    )
            if isinstance(exc, AppError):
                raise
            raise _wrap(exc, stage) from exc

    # ------------------------------------------------------------------
    async def ingest_many(
        self,
        items: Sequence[IngestionInput],
        *,
        progress: ProgressFn | None = None,
    ) -> list[IngestionResult]:
        """Sequential ingestion (used by sync uploads and the job manager)."""
        results: list[IngestionResult] = []
        for item in items:
            results.append(await self.ingest(item, progress=progress))
        return results


def _wrap(exc: Exception, stage: str) -> AppError:
    """Map unexpected exceptions onto the domain error hierarchy."""
    if isinstance(exc, (EmptyDocumentError, LLMError)):
        return exc
    from core.exceptions import IngestionError  # local import avoids cycles

    return IngestionError(
        f"Ingestion failed during {stage}: {exc}",
        details={"stage": stage},
    )
