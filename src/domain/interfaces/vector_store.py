"""Vector store port."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from domain.entities.chunk import TextChunk
from domain.entities.retrieval import ScoredChunk


class VectorStore(Protocol):
    """Contract for the chunk vector index (Qdrant today, anything tomorrow)."""

    async def ensure_collection(self) -> None:
        """Create the collection if missing (idempotent bootstrap)."""
        ...

    async def upsert(
        self,
        chunks: Sequence[TextChunk],
        vectors: Sequence[Sequence[float]],
    ) -> int:
        """Persist chunk vectors + payloads; returns number of points written."""
        ...

    async def search(
        self,
        vector: Sequence[float],
        *,
        limit: int = 5,
        score_threshold: float | None = None,
        document_ids: Sequence[UUID] | None = None,
        filters: dict[str, str | int | bool] | None = None,
    ) -> Sequence[ScoredChunk]:
        """Top-k nearest-neighbour search (optionally scoped to documents)."""
        ...

    async def delete_document(self, document_id: UUID) -> int:
        """Remove all points of a document; returns points deleted."""
        ...

    async def count_document(self, document_id: UUID) -> int:
        """Number of indexed points belonging to one document (dedup probe)."""
        ...

    async def delete_all(self) -> None:
        """Drop every point (collection management / admin reset)."""
        ...

    async def reset_collection(self) -> None:
        """Drop and recreate the collection (admin operation)."""
        ...

    async def count(self) -> int: ...

    async def healthcheck(self) -> bool: ...
