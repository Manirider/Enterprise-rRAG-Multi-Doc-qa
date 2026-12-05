"""Repositories: domain ports implemented against concrete stores.

Each module exposes the production (Postgres) adapter plus an in-memory
adapter with identical behaviour - the latter lets unit tests exercise service
logic without a database, which keeps the test suite fast and deterministic.
"""

from repositories.document_repository import (
    InMemoryDocumentRepository,
    PostgresDocumentRepository,
)
from repositories.message_repository import (
    InMemoryMessageRepository,
    PostgresMessageRepository,
)
from repositories.session_repository import (
    InMemorySessionRepository,
    PostgresSessionRepository,
)

__all__ = [
    "InMemoryDocumentRepository",
    "InMemoryMessageRepository",
    "InMemorySessionRepository",
    "PostgresDocumentRepository",
    "PostgresMessageRepository",
    "PostgresSessionRepository",
]
