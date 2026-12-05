"""Message entity (chat history) with persisted citations."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from domain.entities.citation import Citation


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Message:
    """A single turn in a session.

    Assistant messages persist their citations so history rendering (and any
    later audit) can reproduce exactly what evidence backed the answer.
    """

    session_id: UUID
    role: MessageRole
    content: str
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=_utcnow)
    citations: tuple[Citation, ...] = ()
    token_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_user(self) -> bool:
        return self.role == MessageRole.USER

    def citations_json(self) -> list[dict[str, Any]]:
        return [c.to_dict() for c in self.citations]
