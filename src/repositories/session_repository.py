"""Session repository (SQLAlchemy adapter of the domain port)."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: F401 - documented type

from core.exceptions import NotFoundError
from core.logging import get_logger
from database.mappers import row_to_session, session_to_row
from database.models import SessionRow, utcnow
from database.postgres import Database, affected_rows
from domain.entities.session import Session

logger = get_logger(__name__)


class PostgresSessionRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def add(self, session: Session) -> Session:
        async with self._db.session() as db_session:
            row = session_to_row(session)
            db_session.add(row)
            await db_session.flush()
            logger.info("session.added", extra={"session_id": str(session.id)})
            return row_to_session(row)

    async def get_by_id(self, session_id: UUID) -> Session | None:
        async with self._db.session() as db_session:
            row = await db_session.get(SessionRow, session_id)
            return row_to_session(row) if row else None

    async def list(self, *, limit: int = 50, offset: int = 0) -> Sequence[Session]:
        async with self._db.session() as db_session:
            stmt = (
                select(SessionRow)
                .order_by(SessionRow.updated_at.desc())
                .limit(limit)
                .offset(offset)
            )
            rows = (await db_session.execute(stmt)).scalars().all()
            return [row_to_session(r) for r in rows]

    async def update(self, session: Session) -> Session:
        async with self._db.session() as db_session:
            row = await db_session.get(SessionRow, session.id)
            if row is None:
                raise NotFoundError(f"Session {session.id} not found")
            row.title = session.title
            row.updated_at = utcnow()
            row.message_count = session.message_count
            await db_session.flush()
            return row_to_session(row)

    async def delete(self, session_id: UUID) -> bool:
        async with self._db.session() as db_session:
            result = await db_session.execute(
                delete(SessionRow).where(SessionRow.id == session_id)
            )
            deleted = affected_rows(result) > 0
            if deleted:
                logger.info("session.deleted", extra={"session_id": str(session_id)})
            return deleted

    async def count(self) -> int:
        async with self._db.session() as db_session:
            stmt = select(func.count()).select_from(SessionRow)
            return int((await db_session.execute(stmt)).scalar_one())


class InMemorySessionRepository:
    def __init__(self) -> None:
        self._items: dict[UUID, Session] = {}

    async def add(self, session: Session) -> Session:
        self._items[session.id] = session
        return session

    async def get_by_id(self, session_id: UUID) -> Session | None:
        return self._items.get(session_id)

    async def list(self, *, limit: int = 50, offset: int = 0) -> Sequence[Session]:
        items = sorted(self._items.values(), key=lambda s: s.updated_at, reverse=True)
        return items[offset : offset + limit]

    async def update(self, session: Session) -> Session:
        if session.id not in self._items:
            raise NotFoundError(f"Session {session.id} not found")
        self._items[session.id] = session
        return session

    async def delete(self, session_id: UUID) -> bool:
        return self._items.pop(session_id, None) is not None

    async def count(self) -> int:
        return len(self._items)


__all__ = ["InMemorySessionRepository", "PostgresSessionRepository"]
