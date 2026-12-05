"""Retriever: query -> candidates -> (re-rank) -> threshold decision.

Pipeline (see ``docs/retrieval.md``):

    query
      |  sanitize (done upstream)
      v
    embed query                       [timed: embed]
      v
    dense top-(K * multiplier)        [timed: search]   <- high recall
      v
    hybrid re-ranking (BM25+coverage) [timed: rerank]   <- high precision
      v
    take top-K, compare best score with SCORE_THRESHOLD
      |
      +-- >= threshold -> "grounded"      (context is handed to the LLM)
      +-- <  threshold -> "below_threshold" (LLM is NEVER called)
      +-- no candidates -> "no_documents"
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from core.config import Settings
from core.logging import get_logger
from core.metrics import RETRIEVAL_LATENCY, RETRIEVALS
from domain.entities.retrieval import RetrievalOutcome, ScoredChunk
from domain.interfaces.embedder import Embedder
from domain.interfaces.reranker import Reranker
from domain.interfaces.vector_store import VectorStore
from services.retrieval.rerank import HybridLexicalReranker, IdentityReranker

logger = get_logger(__name__)


@dataclass(slots=True)
class RetrievalResult:
    """Outcome of the retrieval stage for one query."""

    candidates: list[ScoredChunk] = field(default_factory=list)
    outcome: RetrievalOutcome = "no_documents"
    best_score: float = 0.0
    query: str = ""
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def has_context(self) -> bool:
        return self.outcome == "grounded" and bool(self.candidates)


class Retriever:
    """Orchestrates embedding search + hybrid re-ranking + thresholding."""

    def __init__(
        self,
        settings: Settings,
        embedder: Embedder,
        vector_store: VectorStore,
        reranker: Reranker | None = None,
    ) -> None:
        self._settings = settings
        self._embedder = embedder
        self._vector_store = vector_store
        if reranker is not None:
            self._reranker = reranker
        elif settings.ENABLE_RERANKING:
            self._reranker = HybridLexicalReranker()
        else:
            self._reranker = IdentityReranker()

    @property
    def reranker_name(self) -> str:
        return self._reranker.name

    async def retrieve(
        self,
        query: str,
        *,
        top_k: int | None = None,
        threshold: float | None = None,
        document_ids: Sequence[UUID] | None = None,
    ) -> RetrievalResult:
        k = top_k or self._settings.TOP_K
        cutoff = self._settings.SCORE_THRESHOLD if threshold is None else threshold
        started = time.perf_counter()
        result = RetrievalResult(query=query)

        # 1) Query embedding ---------------------------------------------
        t0 = time.perf_counter()
        try:
            vector = await self._embedder.embed_query(query)
        except Exception:
            RETRIEVALS.labels(outcome="error").inc()
            raise
        result.timings["embed_ms"] = (time.perf_counter() - t0) * 1000

        # 2) Dense candidate search (recall-oriented) ----------------------
        t0 = time.perf_counter()
        limit = max(k * self._settings.RETRIEVAL_CANDIDATE_MULTIPLIER, k)
        candidates = await self._vector_store.search(
            vector,
            limit=limit,
            document_ids=document_ids,
        )
        result.timings["search_ms"] = (time.perf_counter() - t0) * 1000

        if not candidates:
            result.outcome = "no_documents"
            result.timings["total_ms"] = (time.perf_counter() - started) * 1000
            RETRIEVALS.labels(outcome="no_documents").inc()
            RETRIEVAL_LATENCY.labels(stage="total").observe(result.timings["total_ms"] / 1000)
            logger.info(
                "retrieval.completed",
                extra={"outcome": "no_documents", "query_length": len(query)},
            )
            return result

        # 3) Hybrid re-ranking --------------------------------------------
        t0 = time.perf_counter()
        ranked = self._reranker.rerank(query, candidates, top_k=k)
        result.timings["rerank_ms"] = (time.perf_counter() - t0) * 1000

        result.candidates = ranked
        result.best_score = ranked[0].score if ranked else 0.0
        result.outcome = "grounded" if result.best_score >= cutoff else "below_threshold"
        result.timings["total_ms"] = (time.perf_counter() - started) * 1000

        RETRIEVALS.labels(outcome=result.outcome).inc()
        RETRIEVAL_LATENCY.labels(stage="total").observe(result.timings["total_ms"] / 1000)
        logger.info(
            "retrieval.completed",
            extra={
                "outcome": result.outcome,
                "best_score": round(result.best_score, 4),
                "candidates": len(result.candidates),
                "reranker": self._reranker.name,
                "timings": {k2: round(v, 2) for k2, v in result.timings.items()},
            },
        )
        return result
