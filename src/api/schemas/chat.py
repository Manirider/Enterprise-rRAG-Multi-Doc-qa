"""Chat / citation DTOs - mirrors the documented API contract."""

from __future__ import annotations

from uuid import UUID

from pydantic import Field, field_validator

from api.schemas.common import ApiModel
from core.security import sanitize_user_input


class ChatRequest(ApiModel):
    query: str = Field(
        min_length=1,
        max_length=4000,
        description="User question (may be a follow-up referencing prior turns)",
        examples=["What was total revenue in 2023?"],
    )
    session_id: UUID | None = Field(
        default=None, description="Conversation session; omitted => new session"
    )
    top_k: int | None = Field(
        default=None, ge=1, le=50, description="Override retrieval depth (default 5)"
    )

    @field_validator("query")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        """Sanitize at the boundary (defence in depth: service sanitizes too)."""
        cleaned = sanitize_user_input(value, max_length=4000)
        if not cleaned:
            raise ValueError("query must contain meaningful text")
        return cleaned


class CitationOut(ApiModel):
    document_id: str
    document_name: str
    page_number: int | None = None
    chunk_id: str
    snippet: str = ""
    score: float = 0.0
    start_page: int | None = None
    end_page: int | None = None


class VerificationOut(ApiModel):
    score: float = 0.0
    passed: bool = False
    reason: str | None = None


class UsageOut(ApiModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatResponse(ApiModel):
    session_id: UUID
    answer: str
    citations: list[CitationOut] = Field(default_factory=list)
    context_found: bool = True
    verification: VerificationOut
    usage: UsageOut
    latency_ms: float = 0.0
