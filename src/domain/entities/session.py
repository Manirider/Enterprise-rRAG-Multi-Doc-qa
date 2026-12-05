"""Conversation session entity."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Session:
    """A conversation thread. Messages belong to exactly one session."""

    id: UUID = field(default_factory=uuid4)
    title: str = "New conversation"
    created_at: datetime = field(default_factory=_utcnow)
    updated_at: datetime = field(default_factory=_utcnow)
    message_count: int = 0

    def touch(self, message_count: int) -> Session:
        from dataclasses import replace

        return replace(
            self,
            updated_at=_utcnow(),
            message_count=message_count,
        )
