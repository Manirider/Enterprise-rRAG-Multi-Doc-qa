"""Message repository (SQLAlchemy adapter of the domain port).

Ordering guarantee
------------------
History reads are ``ORDER BY created_at ASC``. Two messages written inside the
same transaction can share a ``created_at`` value at second/µs granularity, so
``add_many`` assigns strictly increasing timestamps and every read breaks ties
with ``id`` - deterministic history is non-negotiable for a chat system.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, select

from core.logging import get_logger
from database.mappers import message_to_row, row_to_message
from database.models import MessageRow, utcnow
from database.postgres import Database, affected_rows
from domain.entities.message import Message

logger = get_logger(__name__)


class PostgresMessageRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def add(self, message: Message) -> Message:
        async with self._db.session() as session:
            row = message_to_row(message)
            session.add(row)
            await session.flush()
            return row_to_message(row)

    async def add_many(self, messages: Sequence[Message]) -> Sequence[Message]:
        if not messages:
            return []
        async with self._db.session() as session:
            base = max((m.created_at for m in messages), default=utcnow())
            stored: list[MessageRow] = []
            for offset, message in enumerate(messages):
                row = message_to_row(message)
                # Force a strict total order for batch inserts.
                row.created_at = base + timedelta(microseconds=offset)
                session.add(row)
                stored.append(row)
            await session.flush()
            return [row_to_message(r) for r in stored]

    async def get_by_id(self, message_id: UUID) -> Message | None:
        async with self._db.session() as session:
            row = await session.get(MessageRow, message_id)
            return row_to_message(row) if row else None

    async def list_by_session(
        self,
        session_id: UUID,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> Sequence[Message]:
        async with self._db.session() as session:
            stmt = (
                select(MessageRow)
                .where(MessageRow.session_id == session_id)
                .order_by(MessageRow.created_at.asc(), MessageRow.id.asc())
                .offset(offset)
            )
            if limit is not None:
                stmt = stmt.limit(limit)
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_message(r) for r in rows]

    async def recent_history(
        self, session_id: UUID, *, max_messages: int
    ) -> Sequence[Message]:
        """Most recent N messages, returned oldest-first (ready for the prompt)."""
        if max_messages <= 0:
            return []
        async with self._db.session() as session:
            stmt = (
                select(MessageRow)
                .where(MessageRow.session_id == session_id)
                .order_by(MessageRow.created_at.desc(), MessageRow.id.desc())
                .limit(max_messages)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [row_to_message(r) for r in reversed(rows)]

    async def delete_by_session(self, session_id: UUID) -> int:
        async with self._db.session() as session:
            result = await session.execute(
                delete(MessageRow).where(MessageRow.session_id == session_id)
            )
            return affected_rows(result)

    async def count(self) -> int:
        async with self._db.session() as session:
            stmt = select(func.count()).select_from(MessageRow)
            return int((await session.execute(stmt)).scalar_one())

    async def count_by_session(self, session_id: UUID) -> int:
        async with self._db.session() as session:
            stmt = select(func.count()).select_from(MessageRow).where(
                MessageRow.session_id == session_id
            )
            return int((await session.execute(stmt)).scalar_one())


class InMemoryMessageRepository:
    """Dict-backed port implementation for unit tests."""

    def __init__(self) -> None:
        self._items: dict[UUID, Message] = {}

    async def add(self, message: Message) -> Message:
        self._items[message.id] = message
        return message

    async def add_many(self, messages: Sequence[Message]) -> Sequence[Message]:
        for message in messages:
            self._items[message.id] = message
        return list(messages)

    async def get_by_id(self, message_id: UUID) -> Message | None:
        return self._items.get(message_id)

    async def list_by_session(
        self, session_id: UUID, *, limit: int | None = None, offset: int = 0
    ) -> Sequence[Message]:
        items = sorted(
            (m for m in self._items.values() if m.session_id == session_id),
            key=lambda m: (m.created_at, str(m.id)),
        )
        page = items[offset:] if limit is None else items[offset : offset + limit]
        return page

    async def recent_history(
        self, session_id: UUID, *, max_messages: int
    ) -> Sequence[Message]:
        items = await self.list_by_session(session_id)
        return items[-max_messages:] if max_messages > 0 else []

    async def delete_by_session(self, session_id: UUID) -> int:
        doomed = [m.id for m in self._items.values() if m.session_id == session_id]
        for mid in doomed:
            del self._items[mid]
        return len(doomed)

    async def count(self) -> int:
        return len(self._items)

    async def count_by_session(self, session_id: UUID) -> int:
        return sum(1 for m in self._items.values() if m.session_id == session_id)


__all__ = ["InMemoryMessageRepository", "PostgresMessageRepository"]
