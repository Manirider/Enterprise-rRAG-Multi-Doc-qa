"""Text chunk - the atomic unit stored in the vector database."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class TextChunk:
    """A retrievable slice of a document with full provenance metadata.

    Provenance is the heart of the anti-hallucination story: every chunk knows
    exactly which document, which page(s) and which position it came from, so a
    citation can always be traced back to a physical location in the source.
    """

    id: str  # deterministic: f"{document_id}:{chunk_index}"
    document_id: UUID
    filename: str
    text: str
    chunk_index: int
    page_number: int  # primary page (page where the chunk *starts*)
    start_page: int
    end_page: int
    upload_date: datetime
    token_count: int = 0
    char_start: int = 0  # offset inside the flattened document text
    char_end: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def build_id(document_id: UUID, chunk_index: int) -> str:
        return f"{document_id}:{chunk_index}"

    @property
    def page_label(self) -> str:
        """Human readable page label, handles single vs. multi-page chunks."""
        if self.start_page == self.end_page:
            return f"p.{self.start_page}"
        return f"pp.{self.start_page}-{self.end_page}"

    def to_payload(self) -> dict[str, Any]:
        """Payload stored in Qdrant (searchable + retrievable at answer time)."""
        return {
            "chunk_id": self.id,
            "document_id": str(self.document_id),
            "filename": self.filename,
            "page_number": self.page_number,
            "start_page": self.start_page,
            "end_page": self.end_page,
            "chunk_index": self.chunk_index,
            "text": self.text,
            "token_count": self.token_count,
            "upload_date": self.upload_date.isoformat(),
            **self.metadata,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any], *, score: float | None = None) -> TextChunk:
        """Rehydrate a chunk from a Qdrant payload (``score`` ignored here)."""
        from datetime import datetime as _dt

        upload_raw = payload.get("upload_date")
        upload_date = (
            _dt.fromisoformat(upload_raw) if isinstance(upload_raw, str) else _dt.min
        )
        return cls(
            id=payload["chunk_id"],
            document_id=UUID(payload["document_id"]),
            filename=payload["filename"],
            text=payload["text"],
            chunk_index=int(payload.get("chunk_index", 0)),
            page_number=int(payload.get("page_number", 1)),
            start_page=int(payload.get("start_page", payload.get("page_number", 1))),
            end_page=int(payload.get("end_page", payload.get("page_number", 1))),
            upload_date=upload_date,
            token_count=int(payload.get("token_count", 0)),
            metadata={
                k: v
                for k, v in payload.items()
                if k
                not in {
                    "chunk_id",
                    "document_id",
                    "filename",
                    "page_number",
                    "start_page",
                    "end_page",
                    "chunk_index",
                    "text",
                    "token_count",
                    "upload_date",
                }
            },
        )
