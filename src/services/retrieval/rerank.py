"""Second-stage ranking: BM25 + query-term coverage fused with dense similarity.

Why rerank at all?
------------------
First-stage dense retrieval optimises *recall* with a single dot product - it
cannot see exact term matches. A reranker looks at query/candidate interaction:

* **BM25** rewards rare-term matches the embedding may underweight (product
  codes, section headings, exact figures).
* **Coverage** penalises answers whose key terms are missing entirely from the
  candidate, which is a cheap proxy for entailment.

Fusion is a *linear combination in [0, 1]* rather than Reciprocal Rank Fusion:
the pipeline enforces a similarity threshold (default 0.75), and RRF produces
rank-based scores that are not comparable to cosine similarity - RRF would make
the threshold meaningless. (Documented trade-off: RRF is the right tool when
you only need ordering, e.g. merging multiple retrievers with no threshold.)

Everything here is pure, synchronous and deterministic - trivially unit
testable and safe to call from the async pipeline without blocking I/O.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence

from domain.entities.retrieval import ScoredChunk

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.I)
_MIN_TOKEN_LEN = 2

# Weights are intentionally conservative: dense similarity remains dominant so
# the calibrated score threshold keeps meaning, lexical signals only re-order.
DENSE_WEIGHT = 0.60
BM25_WEIGHT = 0.25
COVERAGE_WEIGHT = 0.15

_K1 = 1.5
_B = 0.75


def tokenize(text: str) -> list[str]:
    """Lowercased alphanumeric tokens (numbers kept: they matter in reports)."""
    return [
        match.group(0).lower()
        for match in _TOKEN_RE.finditer(text)
        if len(match.group(0)) >= _MIN_TOKEN_LEN
    ]


def coverage(query: str, document: str) -> float:
    """Fraction of distinct query terms present in ``document`` (0..1)."""
    query_terms = set(tokenize(query))
    if not query_terms:
        return 0.0
    document_terms = set(tokenize(document))
    if not document_terms:
        return 0.0
    return len(query_terms & document_terms) / len(query_terms)


class BM25Scorer:
    """Okapi BM25 over an in-memory candidate corpus.

    The corpus is the (small) candidate set returned by dense retrieval - we
    are *re-ranking* a candidate pool, not searching a collection, so per-query
    index construction is O(N) with N <= a few dozen.
    """

    def __init__(self, corpus: Sequence[Sequence[str]], *, k1: float = _K1, b: float = _B) -> None:
        self._k1 = k1
        self._b = b
        self._docs = [Counter(doc) for doc in corpus]
        self._lengths = [sum(doc.values()) for doc in self._docs]
        self._avg_len = (sum(self._lengths) / len(self._lengths)) if self._lengths else 0.0
        self._n = len(self._docs)

        doc_freq: Counter[str] = Counter()
        for doc in self._docs:
            doc_freq.update(doc.keys())
        self._idf: dict[str, float] = {}
        for term, freq in doc_freq.items():
            # Standard BM25 idf, guarded against freq > n (can happen with
            # repeated terms across identical chunks).
            n_q = self._n - freq + 0.5
            d_q = freq + 0.5
            self._idf[term] = math.log(1.0 + n_q / d_q) if n_q > 0 else 0.1

    def scores(self, query_terms: Sequence[str]) -> list[float]:
        """BM25 score of the query against every document in the corpus."""
        results: list[float] = []
        for doc, length in zip(self._docs, self._lengths, strict=False):
            score = 0.0
            for term in set(query_terms):
                tf = doc.get(term, 0)
                if not tf:
                    continue
                idf = self._idf.get(term, 0.0)
                denom = tf + self._k1 * (1.0 - self._b + self._b * length / (self._avg_len or 1.0))
                score += idf * (tf * (self._k1 + 1.0)) / denom
            results.append(score)
        return results

    @property
    def document_count(self) -> int:
        return self._n


def _minmax(values: Sequence[float]) -> list[float]:
    """Scale to [0, 1]; degenerate inputs map to a neutral 1.0/0.0."""
    if not values:
        return []
    hi = max(values)
    lo = min(values)
    if math.isclose(hi, lo):
        return [1.0 if v > 0 else 0.0 for v in values]
    return [(v - lo) / (hi - lo) for v in values]


class IdentityReranker:
    """No-op reranker (``ENABLE_RERANKING=false``) - keeps dense order/score."""

    name = "none"

    def rerank(
        self, query: str, candidates: Sequence[ScoredChunk], *, top_k: int
    ) -> list[ScoredChunk]:
        return list(candidates[:top_k])


class HybridLexicalReranker:
    """Dense cosine + BM25 + query coverage, weighted and clamped to [0, 1].

    The returned ``ScoredChunk.score`` is the fused score - it is what the
    similarity threshold is evaluated against, so it must stay on the same
    scale as cosine similarity.
    """

    name = "hybrid-lexical"

    def __init__(
        self,
        *,
        dense_weight: float = DENSE_WEIGHT,
        bm25_weight: float = BM25_WEIGHT,
        coverage_weight: float = COVERAGE_WEIGHT,
    ) -> None:
        total = dense_weight + bm25_weight + coverage_weight
        if not math.isclose(total, 1.0, abs_tol=1e-6):
            raise ValueError(f"Reranker weights must sum to 1.0 (got {total})")
        self._weights = (dense_weight, bm25_weight, coverage_weight)

    def rerank(
        self, query: str, candidates: Sequence[ScoredChunk], *, top_k: int
    ) -> list[ScoredChunk]:
        if not candidates:
            return []

        bm25 = BM25Scorer([tokenize(c.chunk.text) for c in candidates])
        bm25_norm = _minmax(bm25.scores(tokenize(query)))
        dense_scores = [c.score for c in candidates]
        coverages = [coverage(query, c.chunk.text) for c in candidates]
        w_dense, w_bm25, w_cov = self._weights

        fused = [
            ScoredChunk(
                chunk=candidate.chunk,
                score=max(
                    0.0,
                    min(
                        1.0,
                        w_dense * dense + w_bm25 * bm25_score + w_cov * cov,
                    ),
                ),
            )
            for candidate, dense, bm25_score, cov in zip(
                candidates, dense_scores, bm25_norm, coverages, strict=False
            )
        ]
        fused.sort(key=lambda item: item.score, reverse=True)
        return fused[:top_k]


def describe_reranking() -> dict[str, float]:
    """Config surface used by /api/stats and docs generation."""
    return {
        "dense_weight": DENSE_WEIGHT,
        "bm25_weight": BM25_WEIGHT,
        "coverage_weight": COVERAGE_WEIGHT,
    }
