"""Document aggregate root."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4


class DocumentStatus(StrEnum):
    """Lifecycle of an uploaded document."""

    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Document:
    """A source file that has been (or is being) ingested."""

    filename: str
    file_type: str  # "pdf" | "docx"
    id: UUID = field(default_factory=uuid4)
    upload_date: datetime = field(default_factory=_utcnow)
    chunk_count: int = 0
    size_bytes: int = 0
    checksum: str = ""  # sha256 hex - enables dedup / idempotent re-upload
    status: DocumentStatus = DocumentStatus.READY
    error: str | None = None
    page_count: int = 0

    def with_chunks(self, chunk_count: int) -> Document:
        return replace(self, chunk_count=chunk_count)

    def mark_processing(self) -> Document:
        return replace(self, status=DocumentStatus.PROCESSING, error=None)

    def mark_ready(self, chunk_count: int, page_count: int) -> Document:
        return replace(
            self,
            status=DocumentStatus.READY,
            chunk_count=chunk_count,
            page_count=page_count,
            error=None,
        )

    def mark_failed(self, error: str) -> Document:
        return replace(self, status=DocumentStatus.FAILED, error=error[:500])
