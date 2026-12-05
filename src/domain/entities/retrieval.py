"""Retrieval result value objects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from domain.entities.chunk import TextChunk


@dataclass(frozen=True, slots=True)
class ScoredChunk:
    """A chunk with its retrieval score (0..1 cosine similarity)."""

    chunk: TextChunk
    score: float

    @property
    def document_id(self) -> str:
        return str(self.chunk.document_id)


RetrievalOutcome = Literal["grounded", "below_threshold", "no_documents"]
