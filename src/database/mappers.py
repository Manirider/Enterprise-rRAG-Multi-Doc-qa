"""SQLAlchemy <-> domain entity mappers.

Mapping lives at the persistence edge (repository layer) so that:
* domain entities stay free of ORM concerns,
* SQLAlchemy rows never leak into application services,
* timezone handling (SQLite returns naive datetimes) is centralized here.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from database.models import ChunkRow, DocumentRow, MessageRow, SessionRow
from domain.entities.chunk import TextChunk
from domain.entities.citation import Citation
from domain.entities.document import Document, DocumentStatus
from domain.entities.message import Message, MessageRole
from domain.entities.session import Session


def ensure_utc(value: datetime | None) -> datetime | None:
    """SQLite drops tzinfo on storage; normalize everything back to UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


# --- documents --------------------------------------------------------------

def document_to_row(doc: Document) -> DocumentRow:
    return DocumentRow(
        id=doc.id,
        filename=doc.filename,
        file_type=doc.file_type,
        upload_date=doc.upload_date,
        chunk_count=doc.chunk_count,
        page_count=doc.page_count,
        size_bytes=doc.size_bytes,
        checksum=doc.checksum,
        status=str(doc.status),
        error=doc.error,
        created_at=doc.upload_date,
        updated_at=doc.upload_date,
    )


def row_to_document(row: DocumentRow) -> Document:
    return Document(
        id=row.id,
        filename=row.filename,
        file_type=row.file_type,
        upload_date=ensure_utc(row.upload_date) or datetime.now(UTC),
        chunk_count=row.chunk_count,
        page_count=row.page_count,
        size_bytes=row.size_bytes,
        checksum=row.checksum,
        status=DocumentStatus(row.status),
        error=row.error,
    )


# --- sessions ---------------------------------------------------------------

def session_to_row(session: Session) -> SessionRow:
    return SessionRow(
        id=session.id,
        title=session.title,
        created_at=session.created_at,
        updated_at=session.updated_at,
        message_count=session.message_count,
    )


def row_to_session(row: SessionRow) -> Session:
    return Session(
        id=row.id,
        title=row.title,
        created_at=ensure_utc(row.created_at) or datetime.now(UTC),
        updated_at=ensure_utc(row.updated_at) or datetime.now(UTC),
        message_count=row.message_count,
    )


# --- messages ---------------------------------------------------------------

def message_to_row(message: Message) -> MessageRow:
    return MessageRow(
        id=message.id,
        session_id=message.session_id,
        role=str(message.role),
        content=message.content,
        created_at=message.created_at,
        citations=[c.to_dict() for c in message.citations],
        token_count=message.token_count,
        meta=dict(message.metadata),
    )


def row_to_message(row: MessageRow) -> Message:
    citations: list[Citation] = []
    for raw in row.citations or []:
        try:
            citations.append(
                Citation(
                    document_id=raw.get("document_id", ""),
                    document_name=raw.get("document_name", ""),
                    page_number=raw.get("page_number"),
                    chunk_id=raw.get("chunk_id", ""),
                    snippet=raw.get("snippet", ""),
                    score=float(raw.get("score", 0.0)),
                    start_page=raw.get("start_page"),
                    end_page=raw.get("end_page"),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue  # tolerate legacy/partial citation rows
    return Message(
        id=row.id,
        session_id=row.session_id,
        role=MessageRole(row.role),
        content=row.content,
        created_at=ensure_utc(row.created_at) or datetime.now(UTC),
        citations=tuple(citations),
        token_count=row.token_count,
        metadata=dict(row.meta or {}),
    )


# --- chunks -----------------------------------------------------------------

def chunk_to_row(chunk: TextChunk) -> ChunkRow:
    return ChunkRow(
        id=chunk.id,
        document_id=chunk.document_id,
        filename=chunk.filename,
        chunk_index=chunk.chunk_index,
        page_number=chunk.page_number,
        start_page=chunk.start_page,
        end_page=chunk.end_page,
        text=chunk.text,
        token_count=chunk.token_count,
        upload_date=chunk.upload_date,
        meta=dict(chunk.metadata),
    )


def row_to_chunk(row: ChunkRow) -> TextChunk:
    return TextChunk(
        id=row.id,
        document_id=row.document_id,
        filename=row.filename,
        text=row.text,
        chunk_index=row.chunk_index,
        page_number=row.page_number,
        start_page=row.start_page,
        end_page=row.end_page,
        upload_date=ensure_utc(row.upload_date) or datetime.now(UTC),
        token_count=row.token_count,
        metadata=dict(row.meta or {}),
    )


def uuid_or_none(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None
