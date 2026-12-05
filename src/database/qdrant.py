"""Qdrant vector store adapter (implements ``domain.interfaces.VectorStore``).

Decisions
---------
* **Async client** end-to-end: ingestion and retrieval never block the event
  loop, which matters because uploads and queries share the same workers.
* **Deterministic point IDs** (``uuid5(chunk.id)``): re-ingesting the same
  document becomes an idempotent upsert instead of producing duplicate points.
* **Payload indexes** on ``document_id`` / ``filename`` are created at bootstrap
  so document-scoped filters (delete-by-document, per-document retrieval) are
  index lookups rather than payload scans.
* Every failure is wrapped in ``VectorStoreError`` so the API layer can return
  a clean 502 without leaking client/transport internals.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Condition,
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    ScoredPoint,
    VectorParams,
)

from core.exceptions import VectorStoreError
from core.logging import get_logger
from core.metrics import RETRIEVAL_LATENCY
from domain.entities.chunk import TextChunk
from domain.entities.retrieval import ScoredChunk

logger = get_logger(__name__)

_BATCH_SIZE = 256


class QdrantVectorStore:
    """Qdrant implementation of the vector store port."""

    def __init__(
        self,
        url: str,
        *,
        api_key: str | None = None,
        collection: str = "document_chunks",
        dimension: int = 1536,
        distance: str = "Cosine",
        timeout: int = 30,
    ) -> None:
        self._collection = collection
        self._dimension = dimension
        self._distance = distance
        self._client = AsyncQdrantClient(
            url=url,
            api_key=api_key,
            timeout=timeout,
            https=url.startswith("https"),
        )

    @property
    def collection(self) -> str:
        return self._collection

    @property
    def client(self) -> AsyncQdrantClient:
        return self._client

    # --- bootstrap ---------------------------------------------------------
    async def ensure_collection(self) -> None:
        try:
            exists = await self._client.collection_exists(self._collection)
            if not exists:
                await self._client.create_collection(
                    collection_name=self._collection,
                    vectors_config=VectorParams(
                        size=self._dimension,
                        distance=Distance[self._distance.upper()],
                    ),
                    # Sparse payloads stay small; on-disk payload keeps RAM low
                    # at the cost of slightly slower payload reads.
                    on_disk_payload=True,
                )
                logger.info(
                    "qdrant.collection_created",
                    extra={"collection": self._collection, "dimension": self._dimension},
                )
            # Payload indexes power document-scoped filters (and are idempotent).
            for field in ("document_id", "filename"):
                await self._client.create_payload_index(
                    collection_name=self._collection,
                    field_name=field,
                    field_schema=PayloadSchemaType.KEYWORD,
                )
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError(
                f"Failed to initialize vector collection: {exc}",
                details={"collection": self._collection},
            ) from exc

    # --- writes ------------------------------------------------------------
    async def upsert(
        self,
        chunks: Sequence[TextChunk],
        vectors: Sequence[Sequence[float]],
    ) -> int:
        if len(chunks) != len(vectors):
            raise VectorStoreError(
                "Chunk/vector length mismatch",
                details={"chunks": len(chunks), "vectors": len(vectors)},
            )
        if not chunks:
            return 0
        try:
            points = [
                PointStruct(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, chunk.id)),
                    vector=[float(x) for x in vector],
                    payload=chunk.to_payload(),
                )
                for chunk, vector in zip(chunks, vectors, strict=False)
            ]
            written = 0
            for start in range(0, len(points), _BATCH_SIZE):
                batch = points[start : start + _BATCH_SIZE]
                await self._client.upsert(
                    collection_name=self._collection, points=batch, wait=True
                )
                written += len(batch)
            return written
        except Exception as exc:
            raise VectorStoreError(f"Vector upsert failed: {exc}") from exc

    # --- reads -------------------------------------------------------------
    async def search(
        self,
        vector: Sequence[float],
        *,
        limit: int = 5,
        score_threshold: float | None = None,
        document_ids: Sequence[UUID] | None = None,
        filters: dict[str, str | int | bool] | None = None,
    ) -> Sequence[ScoredChunk]:
        # ``Condition`` is qdrant's own union for ``Filter.must``; a plain
        # ``list[FieldCondition]`` is invariant and would not be accepted.
        conditions: list[Condition] = []
        if document_ids:
            conditions.append(
                FieldCondition(
                    key="document_id",
                    # qdrant-client >= 1.12: MatchAny takes ``any`` (a JSON-schema
                    # rename of the old ``values`` field).
                    match=MatchAny(any=[str(d) for d in document_ids]),
                )
            )
        for key, value in (filters or {}).items():
            conditions.append(FieldCondition(key=key, match=MatchValue(value=value)))

        query_filter = Filter(must=conditions) if conditions else None
        try:
            with RETRIEVAL_LATENCY.labels(stage="search").time():
                response = await self._client.query_points(
                    collection_name=self._collection,
                    query=[float(x) for x in vector],
                    limit=limit,
                    score_threshold=score_threshold,
                    query_filter=query_filter,
                    with_payload=True,
                    with_vectors=False,
                )
        except Exception as exc:
            raise VectorStoreError(f"Vector search failed: {exc}") from exc

        results: list[ScoredChunk] = []
        for point in response.points:
            payload = point.payload or {}
            if "chunk_id" not in payload:
                continue
            results.append(
                ScoredChunk(chunk=TextChunk.from_payload(payload), score=float(point.score))
            )
        return results

    # --- maintenance -------------------------------------------------------
    async def delete_document(self, document_id: UUID) -> int:
        target = str(document_id)
        try:
            count = await self.count_document(document_id)
            if count == 0:
                return 0
            await self._client.delete(
                collection_name=self._collection,
                points_selector=Filter(
                    must=[FieldCondition(key="document_id", match=MatchValue(value=target))]
                ),
                wait=True,
            )
            return count
        except Exception as exc:
            raise VectorStoreError(f"Vector delete failed: {exc}") from exc

    async def count_document(self, document_id: UUID) -> int:
        try:
            result = await self._client.count(
                collection_name=self._collection,
                count_filter=Filter(
                    must=[
                        FieldCondition(
                            key="document_id", match=MatchValue(value=str(document_id))
                        )
                    ]
                ),
                exact=True,
            )
            return int(result.count)
        except Exception as exc:
            raise VectorStoreError(f"Vector count failed: {exc}") from exc

    async def delete_all(self) -> None:
        """Delete every point. Uses scroll+batch-delete so it works on any
        Qdrant version (an empty ``Filter`` is not guaranteed to match all)."""
        try:
            offset: Any = None
            while True:
                points, offset = await self._client.scroll(
                    collection_name=self._collection,
                    limit=1000,
                    offset=offset,
                    with_payload=False,
                    with_vectors=False,
                )
                if points:
                    await self._client.delete(
                        collection_name=self._collection,
                        points_selector=[p.id for p in points],
                        wait=True,
                    )
                if offset is None:
                    break
        except Exception as exc:
            raise VectorStoreError(f"Vector purge failed: {exc}") from exc

    async def reset_collection(self) -> None:
        # Deleting a non-existent collection is fine.
        with contextlib.suppress(Exception):
            await self._client.delete_collection(self._collection)
        await self.ensure_collection()

    async def count(self) -> int:
        try:
            result = await self._client.count(
                collection_name=self._collection, exact=True
            )
            return int(result.count)
        except Exception as exc:
            raise VectorStoreError(f"Vector count failed: {exc}") from exc

    async def healthcheck(self) -> bool:
        try:
            return bool(await self._client.collection_exists(self._collection))
        except Exception:
            return False

    async def aclose(self) -> None:
        with contextlib.suppress(Exception):
            await self._client.close()


# Re-export for typing convenience in adapters/tests
__all__ = ["QdrantVectorStore", "ScoredPoint"]
