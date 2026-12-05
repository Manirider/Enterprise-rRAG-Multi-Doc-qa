"""Async SQLAlchemy engine / session management.

Decisions
---------
* **Async engine only** - the whole API is async; a sync engine here would
  block the event loop on every query and silently cap throughput.
* **Engine lifecycle owned by the app** - created in the FastAPI lifespan,
  disposed on shutdown, so connections never leak across restarts.
* **SQLite support is first-class for dev/tests** (aiosqlite + StaticPool for
  in-memory DBs) while production uses asyncpg with a bounded pool.
* A ``session_scope()`` context manager gives repositories an explicit
  unit-of-work boundary: commit on success, rollback on exception.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import CursorResult
from sqlalchemy.engine.result import Result
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from core.exceptions import DatabaseError
from core.logging import get_logger

logger = get_logger(__name__)


class Database:
    """Thin wrapper around the async engine + session factory."""

    def __init__(
        self,
        url: str,
        *,
        echo: bool = False,
        pool_size: int = 10,
        max_overflow: int = 20,
    ) -> None:
        self._url = url
        self._echo = echo
        self._pool_size = pool_size
        self._max_overflow = max_overflow
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    # --- lifecycle ---------------------------------------------------------
    def _build_engine(self) -> AsyncEngine:
        kwargs: dict[str, Any] = {"echo": self._echo, "future": True}
        if self._url.startswith("sqlite"):
            # In-memory SQLite needs a single shared connection (StaticPool);
            # file-based SQLite is thread-sensitive by nature.
            kwargs["connect_args"] = {"check_same_thread": False}
            if ":memory:" in self._url:
                kwargs["poolclass"] = StaticPool
        else:
            kwargs.update(
                pool_size=self._pool_size,
                max_overflow=self._max_overflow,
                pool_pre_ping=True,  # survive restarts/idle connections
                pool_recycle=1800,
            )
        return create_async_engine(self._url, **kwargs)

    async def connect(self) -> None:
        if self._engine is not None:
            return
        self._engine = self._build_engine()
        self._session_factory = async_sessionmaker(
            self._engine, expire_on_commit=False, class_=AsyncSession
        )
        # Verify connectivity eagerly: fail fast at boot, not on first request.
        await self.ping()
        logger.info("database.connected", extra={"url": _redact_url(self._url)})

    async def disconnect(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None
            logger.info("database.disconnected")

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        if self._session_factory is None:
            raise DatabaseError("Database is not connected")
        return self._session_factory

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise DatabaseError("Database is not connected")
        return self._engine

    # --- operations --------------------------------------------------------
    async def ping(self) -> bool:
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception as exc:
            logger.warning("database.ping_failed", extra={"error": str(exc)})
            return False

    async def create_all(self) -> None:
        """Create tables (dev/test bootstrap; production uses Alembic)."""
        from database.models import Base

        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def drop_all(self) -> None:
        from database.models import Base

        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Session with commit/rollback semantics (unit of work)."""
        async with self.session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """Alias of :meth:`session` for code that reads better as `transaction`."""
        async with self.session() as session:
            yield session


def affected_rows(result: Result[Any]) -> int:
    """Rows modified by a DML statement.

    ``Session.execute`` is typed as returning the generic ``Result``; DELETE /
    UPDATE actually yield a ``CursorResult``, which is the one carrying
    ``rowcount``. Narrowing here keeps the repositories free of casts.
    """
    if isinstance(result, CursorResult):
        return int(result.rowcount or 0)
    return 0


def _redact_url(url: str) -> str:
    """Hide credentials before logging a connection string."""
    if "@" not in url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    creds, host = rest.rsplit("@", 1)
    user = creds.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"


# --- convenience helpers used by repositories ------------------------------

async def run_in_session(
    database: Database,
    operation: Callable[[AsyncSession], Awaitable[Any]],
) -> Any:
    """Execute one repository operation inside a managed session."""
    async with database.session() as session:
        return await operation(session)
