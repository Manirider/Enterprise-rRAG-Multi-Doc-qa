"""Repository ports (relational persistence contracts)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from domain.entities.chunk import TextChunk
from domain.entities.document import Document
from domain.entities.message import Message
from domain.entities.session import Session


class DocumentRepository(Protocol):
    """Persistence for the Document aggregate."""

    async def add(self, document: Document) -> Document:
        """Insert a new document (idempotent on primary key)."""
        ...

    async def get_by_id(self, document_id: UUID) -> Document | None: ...

    async def get_by_checksum(self, checksum: str) -> Document | None:
        """Used to short-circuit duplicate uploads."""
        ...

    async def list(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        file_type: str | None = None,
    ) -> Sequence[Document]: ...

    async def update(self, document: Document) -> Document:
        """Update an existing document (status, chunk_count, error...)."""
        ...

    async def replace_chunks(
        self, document: Document, chunks: Sequence[TextChunk]
    ) -> Document:
        """Persist the document row **and** its chunk rows atomically.

        Chunks belong to the document aggregate, so they are written in the
        same transaction: a crash can never leave a document claiming
        ``chunk_count=42`` with 0 stored chunks (or orphaned chunk rows).
        """
        ...

    async def list_chunks(self, document_id: UUID) -> Sequence[TextChunk]:
        """All chunks of a document in index order (admin/preview queries)."""
        ...

    async def delete(self, document_id: UUID) -> bool:
        """Hard delete; returns False when the row did not exist."""
        ...

    async def count(self) -> int: ...

    async def count_chunks(self) -> int:
        """Total stored chunks across all documents (admin stats)."""
        ...

    async def find_stale_since(self, since: datetime) -> Sequence[Document]:
        """Documents stuck in processing (crash recovery / admin tooling)."""
        ...


class SessionRepository(Protocol):
    async def add(self, session: Session) -> Session: ...

    async def get_by_id(self, session_id: UUID) -> Session | None: ...

    async def list(self, *, limit: int = 50, offset: int = 0) -> Sequence[Session]: ...

    async def update(self, session: Session) -> Session: ...

    async def delete(self, session_id: UUID) -> bool: ...

    async def count(self) -> int: ...


class MessageRepository(Protocol):
    async def add(self, message: Message) -> Message: ...

    async def add_many(self, messages: Sequence[Message]) -> Sequence[Message]: ...

    async def get_by_id(self, message_id: UUID) -> Message | None: ...

    async def list_by_session(
        self,
        session_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> Sequence[Message]:
        """Chronological (oldest first) message list for a session."""
        ...

    async def recent_history(
        self,
        session_id: UUID,
        *,
        max_messages: int,
    ) -> Sequence[Message]:
        """Most recent ``max_messages`` messages, returned oldest-first."""
        ...

    async def delete_by_session(self, session_id: UUID) -> int: ...

    async def count(self) -> int: ...

    async def count_by_session(self, session_id: UUID) -> int: ...
