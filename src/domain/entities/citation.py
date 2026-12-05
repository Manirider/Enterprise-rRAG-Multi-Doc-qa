"""Citation value object - the contract for every grounded claim."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Citation:
    """Points an answer back to a specific chunk of a specific page.

    ``score`` is the retrieval similarity so the UI can surface confidence, and
    ``snippet`` gives the user enough context to verify without a second call.
    """

    document_id: str
    document_name: str
    page_number: int | None
    chunk_id: str
    snippet: str
    score: float = 0.0
    start_page: int | None = None
    end_page: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "document_name": self.document_name,
            "page_number": self.page_number,
            "chunk_id": self.chunk_id,
            "snippet": self.snippet,
            "score": round(float(self.score), 4),
            "start_page": self.start_page,
            "end_page": self.end_page,
        }

    @staticmethod
    def make_snippet(text: str, limit: int = 240) -> str:
        collapsed = " ".join(text.split())
        if len(collapsed) <= limit:
            return collapsed
        return collapsed[: limit - 1].rstrip() + "…"
