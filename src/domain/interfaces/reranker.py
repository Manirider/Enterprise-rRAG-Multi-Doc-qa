"""Reranker port - second-stage relevance ordering."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from domain.entities.retrieval import ScoredChunk


class Reranker(Protocol):
    """Re-orders candidate chunks for the *query*.

    First-stage (dense) retrieval optimises recall; the reranker optimises
    precision by looking at query/candidate interaction signals that a single
    embedding dot-product cannot express (lexical overlap, term coverage,
    positional cues).
    """

    @property
    def name(self) -> str: ...

    def rerank(
        self,
        query: str,
        candidates: Sequence[ScoredChunk],
        *,
        top_k: int,
    ) -> list[ScoredChunk]:
        """Return up to ``top_k`` candidates, best first. Must be pure/sync."""
        ...
