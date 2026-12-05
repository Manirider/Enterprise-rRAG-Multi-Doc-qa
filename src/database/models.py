"""SQLAlchemy 2.0 ORM models (persistence schema).

Schema design & indexing decisions
----------------------------------
``documents``
  * ``PK id`` (UUID) - stable handle used by APIs, FKs and vector payloads.
  * ``ix_documents_upload_date`` - the default listing is "newest first";
    without it, the admin list page degrades to a full scan as the table grows
    (PostgreSQL can also walk the B-tree backwards for DESC ordering).
  * ``ix_documents_status`` - admin filters + "stuck processing" sweeps scan a
    tiny slice (ready/processing/failed) instead of the whole table.
  * ``uq_documents_checksum`` - idempotent uploads: re-uploading identical bytes
    is detected in O(log n) and short-circuited *before* embedding costs.

``sessions``
  * ``ix_sessions_created_at`` - sidebar ordering by recency.

``messages``
  * ``ix_messages_session_created`` **composite** - every history read is
    ``WHERE session_id = ? ORDER BY created_at`` (the hot path of chat). The
    composite index makes it a pure index-range scan; a single-column index on
    session_id alone would still require a sort step.
  * ``FK session_id ... ON DELETE CASCADE`` - deleting a session atomically
    removes its messages at the DB level; no orphan-cleanup job needed.
  * ``citations`` stored as JSON - written once with the answer and read back
    wholesale; normalising into a table would add joins for zero query value.

``document_chunks``
  * Relational twin of the Qdrant payload. Why keep it?
    (a) admin/source-preview queries ("all chunks of page 12") are trivial SQL,
    (b) FK cascade gives referential integrity when a document is deleted,
    (c) ops tooling can reconcile vector DB vs relational DB.
  * ``PK chunk_id`` = the deterministic ``"<doc_uuid>:<index>"`` string that is
    also the Qdrant payload value - joins by construction.
  * ``uq_document_chunks_doc_index`` UNIQUE - one row per chunk per document and
    covers "fetch all chunks of a document in order" as an index scan.

Conventions: timezone-aware UTC timestamps everywhere; explicit index names
(required for stable migration tooling).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID  # noqa: N811 - dialect alias
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import JSON, TypeDecorator


def utcnow() -> datetime:
    return datetime.now(UTC)


class GUID(TypeDecorator):
    """Platform-independent UUID: native UUID on Postgres, CHAR(36) elsewhere."""

    impl = CHAR
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(PgUUID(as_uuid=True))
        return dialect.type_descriptor(CHAR(36))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        return value if dialect.name == "postgresql" else str(value)

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None or isinstance(value, uuid.UUID):
            return value
        return uuid.UUID(str(value))


class JSONPortable(TypeDecorator):
    """JSONB on Postgres (binary + GIN-able), plain JSON on SQLite."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


# Naming convention lives on the MetaData (documented, migration-safe pattern).
METADATA = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)


# Declarative type mapping: Python annotations that must serialize through the
# portable JSON type instead of being interpreted as ORM relationships.
TYPE_ANNOTATION_MAP: dict[Any, Any] = {
    dict[str, Any]: JSONPortable,
    list[Any]: JSONPortable,
    list[dict[str, Any]]: JSONPortable,
}


class Base(DeclarativeBase):
    metadata = METADATA

    type_annotation_map = TYPE_ANNOTATION_MAP


class DocumentRow(Base):
    __tablename__ = "documents"

    __table_args__ = (UniqueConstraint("checksum", name="uq_documents_checksum"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)
    upload_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ready")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    chunks: Mapped[list[ChunkRow]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )


class SessionRow(Base):
    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(
        String(255), nullable=False, default="New conversation"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    messages: Mapped[list[MessageRow]] = relationship(
        back_populates="session", cascade="all, delete-orphan", passive_deletes=True
    )


class MessageRow(Base):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONPortable(), nullable=False, default=list
    )
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONPortable(), nullable=False, default=dict
    )

    session: Mapped[SessionRow] = relationship(back_populates="messages")


class ChunkRow(Base):
    __tablename__ = "document_chunks"

    __table_args__ = (
        UniqueConstraint(
            "document_id", "chunk_index", name="uq_document_chunks_doc_index"
        ),
    )

    id: Mapped[str] = mapped_column(String(80), primary_key=True)  # "<doc_uuid>:<idx>"
    document_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    start_page: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    end_page: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    upload_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONPortable(), nullable=False, default=dict
    )

    document: Mapped[DocumentRow] = relationship(back_populates="chunks")


# ---------------------------------------------------------------------------
# Indexes are attached after table construction so they reference real Column
# objects (avoids any ambiguity around declarative string/element resolution).
# Uniqueness constraints live in each class's ``__table_args__``.
# ---------------------------------------------------------------------------
Index("ix_documents_upload_date", DocumentRow.__table__.c.upload_date)
Index("ix_documents_status", DocumentRow.__table__.c.status)

Index("ix_sessions_created_at", SessionRow.__table__.c.created_at)

Index(
    "ix_messages_session_created",
    MessageRow.__table__.c.session_id,
    MessageRow.__table__.c.created_at,
)

Index("ix_document_chunks_page", ChunkRow.__table__.c.page_number)
Index("ix_document_chunks_document", ChunkRow.__table__.c.document_id)

# Convenience alias used by ``create_all`` / migration tooling
TABLES = METADATA
