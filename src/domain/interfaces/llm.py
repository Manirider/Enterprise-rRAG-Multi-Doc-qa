"""LLM port."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class LLMResult:
    """Normalized completion result with usage accounting."""

    content: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    finish_reason: str | None = None
    latency_ms: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True, slots=True)
class LLMStreamEvent:
    """One chunk of a streaming completion."""

    type: str  # "delta" | "done" | "error"
    data: str = ""
    result: LLMResult | None = None


class LLMClient(Protocol):
    """Chat completion contract used by the query pipeline."""

    @property
    def model(self) -> str: ...

    async def complete(
        self,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_mode: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> LLMResult: ...

    def stream(
        self,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_mode: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> AsyncIterator[LLMStreamEvent]: ...

    async def healthcheck(self) -> bool: ...
