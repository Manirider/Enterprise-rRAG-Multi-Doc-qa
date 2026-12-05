"""Token accounting used for cost control and history truncation.

``tiktoken`` gives exact counts for OpenAI models, but it may need to fetch
encoding files on first use (network). Every helper therefore degrades to a
conservative ~4-chars/token estimate so the platform keeps working offline.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

_FALLBACK_CHARS_PER_TOKEN = 4


@lru_cache(maxsize=8)
def _encoding_for(model: str) -> Any:
    import tiktoken  # imported lazily: optional at runtime

    try:
        return tiktoken.encoding_for_model(model)
    except Exception:
        return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str, model: str | None = None) -> int:
    """Exact token count when possible, estimate otherwise."""
    if not text:
        return 0
    try:
        return len(_encoding_for(model or "gpt-4o").encode(text))
    except Exception:
        return max(1, len(text) // _FALLBACK_CHARS_PER_TOKEN)


def truncate_to_tokens(text: str, max_tokens: int, model: str | None = None) -> str:
    """Cut ``text`` so it fits within ``max_tokens`` (no mid-word surgery when
    the tokenizer is available)."""
    if max_tokens <= 0:
        return ""
    if count_tokens(text, model) <= max_tokens:
        return text
    try:
        tokens = _encoding_for(model or "gpt-4o").encode(text)[:max_tokens]
        return _encoding_for(model or "gpt-4o").decode(tokens)
    except Exception:
        return text[: max_tokens * _FALLBACK_CHARS_PER_TOKEN]


class TokenCounter:
    """Small object with a bound model - keeps call sites clean."""

    def __init__(self, model: str | None = None) -> None:
        self.model = model

    def count(self, text: str) -> int:
        return count_tokens(text, self.model)

    def truncate(self, text: str, max_tokens: int) -> str:
        return truncate_to_tokens(text, max_tokens, self.model)

    def __call__(self, text: str) -> int:  # ergonomic alias
        return self.count(text)
