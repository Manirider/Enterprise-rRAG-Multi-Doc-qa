"""Repository integration tests against a real SQLite database (SQLAlchemy).

These exercise the actual ORM mappings, transactions and SQL emitted by the
Postgres adapters - the same code path production runs (SQLite swaps the
dialect only).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from core.config import Settings
from database.postgres import Database
from domain.entities.chunk import TextChunk
from domain.entities.document import Document, DocumentStatus
from domain.entities.message import Message, MessageRole
from domain.entities.session import Session
from repositories.document_repository import PostgresDocumentRepository
from repositories.message_repository import PostgresMessageRepository
from repositories.session_repository import PostgresSessionRepository

pytestmark = pytest.mark.integration


@pytest.fixture
async def database():
    settings = Settings(
        ENVIRONMENT="test",
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        OPENAI_API_KEY="test-key",
        QDRANT_URL="http://qdrant.invalid:6333",
    )
    db = Database(settings.DATABASE_URL)
    await db.connect()
    await db.create_all()
    yield db
    await db.disconnect()


def _document(**overrides) -> Document:
    payload = {
        "filename": "report.pdf",
        "file_type": "pdf",
        "size_bytes": 1024,
        "checksum": uuid4().hex,
    }
    payload.update(overrides)
    return Document(**payload)


def _chunk(document: Document, index: int = 0, text: str = "chunk text") -> TextChunk:
    return TextChunk(
        id=TextChunk.build_id(document.id, index),
        document_id=document.id,
        filename=document.filename,
        text=text,
        chunk_index=index,
        page_number=1,
        start_page=1,
        end_page=1,
        upload_date=document.upload_date,
        token_count=4,
        char_start=0,
        char_end=len(text),
        metadata={"strategy": "recursive"},
    )


class TestDocumentRepository:
    async def test_add_and_get_by_id(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        stored = await repo.add(_document())
        fetched = await repo.get_by_id(stored.id)
        assert fetched is not None
        assert fetched.id == stored.id
        assert fetched.status == DocumentStatus.READY or fetched.status.value == "ready"

    async def test_get_by_checksum_enables_dedup(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        doc = _document()
        await repo.add(doc)
        found = await repo.get_by_checksum(doc.checksum)
        assert found is not None
        assert found.id == doc.id
        assert await repo.get_by_checksum("no-such-checksum") is None

    async def test_list_orders_newest_first(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        first = await repo.add(_document(filename="a.pdf", checksum="a" * 64))
        second = await repo.add(_document(filename="b.pdf", checksum="b" * 64))
        listed = await repo.list()
        assert [d.filename for d in listed] == ["b.pdf", "a.pdf"]
        assert first.id != second.id

    async def test_list_limit_offset(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        for i in range(5):
            await repo.add(_document(filename=f"f{i}.pdf", checksum=str(i) * 64))
        page = await repo.list(limit=2, offset=2)
        assert len(page) == 2

    async def test_update(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        doc = await repo.add(_document())
        doc = doc.mark_processing()
        updated = await repo.update(doc)
        assert updated.status == DocumentStatus.PROCESSING
        fetched = await repo.get_by_id(doc.id)
        assert fetched is not None and fetched.status == DocumentStatus.PROCESSING

    async def test_delete(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        doc = await repo.add(_document())
        assert await repo.delete(doc.id) is True
        assert await repo.get_by_id(doc.id) is None
        assert await repo.delete(doc.id) is False

    async def test_replace_chunks_is_atomic(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        doc = await repo.add(_document())
        ready = doc.mark_ready(chunk_count=2, page_count=1)
        stored = await repo.replace_chunks(ready, [_chunk(doc, 0), _chunk(doc, 1)])
        assert stored.chunk_count == 2

        chunks = await repo.list_chunks(doc.id)
        assert len(chunks) == 2

        # Replacing with fewer chunks must remove the stale ones.
        await repo.replace_chunks(
            ready.mark_ready(chunk_count=1, page_count=1), [_chunk(doc, 0, "new")]
        )
        chunks = await repo.list_chunks(doc.id)
        assert len(chunks) == 1
        assert chunks[0].text == "new"

    async def test_replace_chunks_rolls_back_on_failure(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        doc = await repo.add(_document())
        ready = doc.mark_ready(chunk_count=1, page_count=1)
        await repo.replace_chunks(ready, [_chunk(doc, 0)])

        # A chunk with a duplicate primary key fails the transaction; the
        # original chunk must survive (atomicity).
        duplicate = _chunk(doc, 0, "imposter")
        with pytest.raises(IntegrityError):
            await repo.replace_chunks(ready, [duplicate, duplicate])
        chunks = await repo.list_chunks(doc.id)
        assert len(chunks) == 1
        assert chunks[0].text == "chunk text"

    async def test_counts(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        doc = await repo.add(_document())
        await repo.replace_chunks(
            doc.mark_ready(chunk_count=2, page_count=1), [_chunk(doc, 0), _chunk(doc, 1)]
        )
        assert await repo.count() == 1
        assert await repo.count_chunks() == 2

    async def test_find_stale_since(self, database: Database) -> None:
        # Staleness = updated_at < cutoff, so a freshly written row is only
        # "stale" relative to a future cutoff (and not relative to the past).
        repo = PostgresDocumentRepository(database)
        processing = await repo.add(_document(checksum="c" * 64))
        await repo.update(processing.mark_processing())
        past = datetime.now(UTC) - timedelta(seconds=1)
        assert await repo.find_stale_since(past) == []
        future = datetime.now(UTC) + timedelta(hours=1)
        stale = await repo.find_stale_since(future)
        assert len(stale) == 1
        assert stale[0].id == processing.id
        assert stale[0].status == DocumentStatus.PROCESSING

    async def test_list_chunks_preserves_order(self, database: Database) -> None:
        repo = PostgresDocumentRepository(database)
        doc = await repo.add(_document())
        chunks = [_chunk(doc, i, f"text {i}") for i in range(3)]
        await repo.replace_chunks(doc.mark_ready(chunk_count=3, page_count=1), chunks)
        listed = await repo.list_chunks(doc.id)
        assert [c.chunk_index for c in listed] == [0, 1, 2]


class TestSessionRepository:
    async def test_add_get_delete(self, database: Database) -> None:
        repo = PostgresSessionRepository(database)
        session = await repo.add(Session(title="T1"))
        fetched = await repo.get_by_id(session.id)
        assert fetched is not None
        assert fetched.title == "T1"
        assert await repo.delete(session.id) is True
        assert await repo.get_by_id(session.id) is None

    async def test_update_title_and_count(self, database: Database) -> None:
        from dataclasses import replace

        repo = PostgresSessionRepository(database)
        session = await repo.add(Session())
        updated = await repo.update(
            replace(session, title="Renamed", message_count=7)
        )
        assert updated.title == "Renamed"
        fetched = await repo.get_by_id(session.id)
        assert fetched is not None
        assert fetched.title == "Renamed"
        assert fetched.message_count == 7

    async def test_list_and_count(self, database: Database) -> None:
        repo = PostgresSessionRepository(database)
        for i in range(3):
            await repo.add(Session(title=f"s{i}"))
        assert await repo.count() == 3
        assert len(await repo.list(limit=2)) == 2

    async def test_update_missing_session_raises(self, database: Database) -> None:
        from core.exceptions import NotFoundError

        repo = PostgresSessionRepository(database)
        with pytest.raises(NotFoundError):
            await repo.update(Session(title="ghost"))


class TestMessageRepository:
    async def test_add_and_list_by_session(self, database: Database) -> None:
        sessions = PostgresSessionRepository(database)
        messages = PostgresMessageRepository(database)
        session = await sessions.add(Session())
        await messages.add(
            Message(session_id=session.id, role=MessageRole.USER, content="q1")
        )
        await messages.add(
            Message(session_id=session.id, role=MessageRole.ASSISTANT, content="a1")
        )
        listed = await messages.list_by_session(session.id)
        assert [m.content for m in listed] == ["q1", "a1"]

    async def test_recent_history_newest_first(self, database: Database) -> None:
        sessions = PostgresSessionRepository(database)
        messages = PostgresMessageRepository(database)
        session = await sessions.add(Session())
        for i in range(6):
            await messages.add(
                Message(
                    session_id=session.id,
                    role=MessageRole.USER if i % 2 == 0 else MessageRole.ASSISTANT,
                    content=f"turn {i}",
                )
            )
        history = await messages.recent_history(session.id, max_messages=4)
        # Newest window, returned oldest-first (ready for prompt assembly).
        assert [m.content for m in history] == ["turn 2", "turn 3", "turn 4", "turn 5"]

    async def test_delete_by_session(self, database: Database) -> None:
        sessions = PostgresSessionRepository(database)
        messages = PostgresMessageRepository(database)
        session = await sessions.add(Session())
        other = await sessions.add(Session())
        await messages.add(Message(session_id=session.id, role=MessageRole.USER, content="x"))
        await messages.add(Message(session_id=other.id, role=MessageRole.USER, content="y"))
        assert await messages.delete_by_session(session.id) == 1
        assert await messages.count_by_session(other.id) == 1

    async def test_counts(self, database: Database) -> None:
        sessions = PostgresSessionRepository(database)
        messages = PostgresMessageRepository(database)
        session = await sessions.add(Session())
        await messages.add(Message(session_id=session.id, role=MessageRole.USER, content="x"))
        await messages.add(Message(session_id=session.id, role=MessageRole.ASSISTANT, content="y"))
        assert await messages.count() == 2
        assert await messages.count_by_session(session.id) == 2

    async def test_add_many(self, database: Database) -> None:
        sessions = PostgresSessionRepository(database)
        messages = PostgresMessageRepository(database)
        session = await sessions.add(Session())
        await messages.add_many(
            [
                Message(session_id=session.id, role=MessageRole.USER, content=f"m{i}")
                for i in range(4)
            ]
        )
        assert await messages.count_by_session(session.id) == 4

    async def test_citations_roundtrip(self, database: Database) -> None:
        from domain.entities.citation import Citation

        sessions = PostgresSessionRepository(database)
        messages = PostgresMessageRepository(database)
        session = await sessions.add(Session())
        citation = Citation(
            document_id=str(uuid4()),
            document_name="report.pdf",
            page_number=3,
            chunk_id="chunk-1",
            snippet="snippet",
            score=0.91,
        )
        await messages.add(
            Message(
                session_id=session.id,
                role=MessageRole.ASSISTANT,
                content="answer",
                citations=(citation,),
            )
        )
        stored = await messages.list_by_session(session.id)
        assert len(stored[0].citations) == 1
        assert stored[0].citations[0].page_number == 3
        assert stored[0].citations[0].document_name == "report.pdf"

    async def test_get_by_id(self, database: Database) -> None:
        sessions = PostgresSessionRepository(database)
        messages = PostgresMessageRepository(database)
        session = await sessions.add(Session())
        created = await messages.add(
            Message(session_id=session.id, role=MessageRole.USER, content="find me")
        )
        fetched = await messages.get_by_id(created.id)
        assert fetched is not None and fetched.content == "find me"
        assert await messages.get_by_id(uuid4()) is None
