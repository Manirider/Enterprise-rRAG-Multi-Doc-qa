"""Embedding port."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol


class Embedder(Protocol):
    """Turns text into vectors - batch aware, retry aware, cost aware."""

    @property
    def model(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch of texts, preserving input order.

        Implementations must handle batching, rate limits and retries internally
        so callers can pass arbitrary batch sizes.
        """
        ...

    async def embed_query(self, text: str) -> list[float]:
        """Embed a single query (delegates to ``embed_texts``)."""
        ...

    async def healthcheck(self) -> bool: ...
