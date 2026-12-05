"""Document repository (SQLAlchemy adapter of the domain port)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select

from core.exceptions import DatabaseError, NotFoundError
from core.logging import get_logger
from database.mappers import chunk_to_row, document_to_row, row_to_chunk, row_to_document
from database.models import ChunkRow, DocumentRow, utcnow
from database.postgres import Database, affected_rows
from domain.entities.chunk import TextChunk
from domain.entities.document import Document

logger = get_logger(__name__)


class PostgresDocumentRepository:
    """Async, session-per-operation implementation of ``DocumentRepository``."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def add(self, document: Document) -> Document:
        async with self._db.session() as session:
            row = document_to_row(document)
            session.add(row)
            await session.flush()
            logger.info(
                "document.added",
                extra={"document_id": str(document.id), "file": document.filename},
            )
            return row_to_document(row)

    async def get_by_id(self, document_id: UUID) -> Document | None:
        async with self._db.session() as session:
            row = await session.get(DocumentRow, document_id)
            return row_to_document(row) if row else None

    async def get_by_checksum(self, checksum: str) -> Document | None:
        if not checksum:
            return None
        async with self._db.session() as session:
            stmt = select(DocumentRow).where(DocumentRow.checksum == checksum).limit(1)
            row = (await session.execute(stmt)).scalar_one_or_none()
            return row_to_document(row) if row else None

    async def list(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        file_type: str | None = None,
    ) -> Sequence[Document]:
        async with self._db.session() as session:
            stmt = select(DocumentRow)
            if file_type:
                stmt = stmt.where(DocumentRow.file_type == file_type)
            stmt = stmt.order_by(DocumentRow.upload_date.desc()).limit(limit).offset(offset)
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_document(r) for r in rows]

    async def update(self, document: Document) -> Document:
        async with self._db.session() as session:
            row = await session.get(DocumentRow, document.id)
            if row is None:
                raise NotFoundError(
                    f"Document {document.id} not found", details={"document_id": str(document.id)}
                )
            row.filename = document.filename
            row.file_type = document.file_type
            row.chunk_count = document.chunk_count
            row.page_count = document.page_count
            row.size_bytes = document.size_bytes
            row.checksum = document.checksum
            row.status = str(document.status)
            row.error = document.error
            row.updated_at = utcnow()
            await session.flush()
            return row_to_document(row)

    async def delete(self, document_id: UUID) -> bool:
        async with self._db.session() as session:
            result = await session.execute(
                delete(DocumentRow).where(DocumentRow.id == document_id)
            )
            deleted = affected_rows(result) > 0
            if deleted:
                logger.info("document.deleted", extra={"document_id": str(document_id)})
            return deleted

    async def replace_chunks(
        self, document: Document, chunks: Sequence[TextChunk]
    ) -> Document:
        """Single transaction: document row + full chunk set (delete-then-insert)."""
        async with self._db.session() as session:
            await session.execute(
                delete(ChunkRow).where(ChunkRow.document_id == document.id)
            )
            if chunks:
                session.add_all([chunk_to_row(chunk) for chunk in chunks])

            row = await session.get(DocumentRow, document.id)
            if row is None:
                row = document_to_row(document)
                session.add(row)
            else:
                row.filename = document.filename
                row.file_type = document.file_type
                row.chunk_count = document.chunk_count
                row.page_count = document.page_count
                row.size_bytes = document.size_bytes
                row.checksum = document.checksum
                row.status = str(document.status)
                row.error = document.error
                row.updated_at = utcnow()
            await session.flush()
            logger.info(
                "document.chunks_persisted",
                extra={
                    "document_id": str(document.id),
                    "chunks": len(chunks),
                    "status": str(document.status),
                },
            )
            return row_to_document(row)

    async def list_chunks(self, document_id: UUID) -> Sequence[TextChunk]:
        async with self._db.session() as session:
            stmt = (
                select(ChunkRow)
                .where(ChunkRow.document_id == document_id)
                .order_by(ChunkRow.chunk_index.asc())
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_chunk(r) for r in rows]

    async def count(self) -> int:
        async with self._db.session() as session:
            stmt = select(func.count()).select_from(DocumentRow)
            return int((await session.execute(stmt)).scalar_one())

    async def count_chunks(self) -> int:
        async with self._db.session() as session:
            stmt = select(func.count()).select_from(ChunkRow)
            return int((await session.execute(stmt)).scalar_one())

    async def find_stale_since(self, since: datetime) -> Sequence[Document]:
        async with self._db.session() as session:
            stmt = (
                select(DocumentRow)
                .where(
                    DocumentRow.status == "processing",
                    DocumentRow.updated_at < since,
                )
                .limit(100)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_document(r) for r in rows]


class InMemoryDocumentRepository:
    """Dict-backed port implementation for fast unit tests (no DB needed)."""

    def __init__(self) -> None:
        self._items: dict[UUID, Document] = {}
        self._chunks: dict[UUID, list[TextChunk]] = {}

    async def add(self, document: Document) -> Document:
        self._items[document.id] = document
        return document

    async def get_by_id(self, document_id: UUID) -> Document | None:
        return self._items.get(document_id)

    async def get_by_checksum(self, checksum: str) -> Document | None:
        return next((d for d in self._items.values() if d.checksum == checksum), None)

    async def list(
        self, *, limit: int = 100, offset: int = 0, file_type: str | None = None
    ) -> Sequence[Document]:
        items = sorted(self._items.values(), key=lambda d: d.upload_date, reverse=True)
        if file_type:
            items = [d for d in items if d.file_type == file_type]
        return items[offset : offset + limit]

    async def update(self, document: Document) -> Document:
        if document.id not in self._items:
            raise NotFoundError(f"Document {document.id} not found")
        self._items[document.id] = document
        return document

    async def delete(self, document_id: UUID) -> bool:
        self._chunks.pop(document_id, None)
        return self._items.pop(document_id, None) is not None

    async def replace_chunks(
        self, document: Document, chunks: Sequence[TextChunk]
    ) -> Document:
        self._items[document.id] = document
        self._chunks[document.id] = list(chunks)
        return document

    async def list_chunks(self, document_id: UUID) -> Sequence[TextChunk]:
        return sorted(
            self._chunks.get(document_id, []), key=lambda c: c.chunk_index
        )

    async def count(self) -> int:
        return len(self._items)

    async def count_chunks(self) -> int:
        return sum(len(chunks) for chunks in self._chunks.values())

    async def find_stale_since(self, since: datetime) -> Sequence[Document]:
        return [
            d
            for d in self._items.values()
            if str(d.status) == "processing" and d.upload_date < since
        ]


__all__ = ["DatabaseError", "InMemoryDocumentRepository", "PostgresDocumentRepository"]
