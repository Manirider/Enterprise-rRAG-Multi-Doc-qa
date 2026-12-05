"""Session / message DTOs."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import Field

from api.schemas.chat import CitationOut
from api.schemas.common import ApiModel


class SessionCreateRequest(ApiModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)


class SessionOut(ApiModel):
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class SessionListResponse(ApiModel):
    sessions: list[SessionOut]


class SessionResponse(ApiModel):
    session: SessionOut


class MessageOut(ApiModel):
    id: UUID
    role: str
    content: str
    created_at: datetime
    citations: list[CitationOut] = Field(default_factory=list)


class MessageListResponse(ApiModel):
    messages: list[MessageOut]


class DeleteSessionResponse(ApiModel):
    success: bool = True
    deleted_messages: int = 0
