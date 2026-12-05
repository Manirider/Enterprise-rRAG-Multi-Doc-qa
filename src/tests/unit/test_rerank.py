"""Reranking: tokenization, coverage, BM25, hybrid fusion, identity passthrough."""

from __future__ import annotations

import pytest

from domain.entities.chunk import TextChunk
from domain.entities.retrieval import ScoredChunk
from services.retrieval.rerank import (
    BM25Scorer,
    HybridLexicalReranker,
    IdentityReranker,
    coverage,
    describe_reranking,
    tokenize,
)

pytestmark = pytest.mark.unit


def _scored(text: str, score: float, index: int = 0) -> ScoredChunk:
    from uuid import uuid4

    doc_id = uuid4()
    return ScoredChunk(
        chunk=TextChunk(
            id=f"{doc_id}-{index}",
            document_id=doc_id,
            filename="doc.pdf",
            text=text,
            chunk_index=index,
            page_number=1,
            start_page=1,
            end_page=1,
            upload_date=None,
            token_count=10,
            char_start=0,
            char_end=len(text),
            metadata={},
        ),
        score=score,
    )


class TestTokenize:
    def test_lowercases_and_splits(self) -> None:
        assert tokenize("Cloud Revenue 2023") == ["cloud", "revenue", "2023"]

    def test_drops_single_characters(self) -> None:
        assert tokenize("a bc d ef") == ["bc", "ef"]

    def test_keeps_multi_digit_numbers(self) -> None:
        # Single digits are dropped (min token length 2); multi-digit numbers
        # like years and figures survive because reports depend on them.
        assert "2023" in tokenize("fiscal 2023 results")
        assert "42" in tokenize("figure 42")


class TestCoverage:
    def test_full_overlap(self) -> None:
        assert coverage("cloud revenue", "cloud revenue grew") == 1.0

    def test_partial_overlap(self) -> None:
        assert coverage("cloud revenue profit", "cloud revenue") == pytest.approx(2 / 3)

    def test_no_overlap(self) -> None:
        assert coverage("alpha beta", "gamma delta") == 0.0

    def test_empty_query(self) -> None:
        assert coverage("", "anything") == 0.0

    def test_empty_document(self) -> None:
        assert coverage("query", "") == 0.0


class TestBM25:
    def test_matching_doc_scores_higher(self) -> None:
        scorer = BM25Scorer(
            [tokenize("cloud revenue growth"), tokenize("unrelated text here")]
        )
        scores = scorer.scores(tokenize("cloud revenue"))
        assert scores[0] > scores[1]

    def test_non_matching_doc_scores_zero(self) -> None:
        scorer = BM25Scorer([tokenize("alpha beta"), tokenize("gamma delta")])
        assert scorer.scores(["zzz"])[0] == 0.0

    def test_document_count(self) -> None:
        assert BM25Scorer([["a"], ["b"], ["c"]]).document_count == 3

    def test_empty_corpus(self) -> None:
        scorer = BM25Scorer([])
        assert scorer.scores(["anything"]) == []


class TestHybridReranker:
    def test_weights_must_sum_to_one(self) -> None:
        with pytest.raises(ValueError):
            HybridLexicalReranker(dense_weight=0.5, bm25_weight=0.5, coverage_weight=0.5)

    def test_scores_stay_in_unit_interval(self) -> None:
        reranker = HybridLexicalReranker()
        candidates = [
            _scored("cloud revenue grew 27 percent", 0.9),
            _scored("nothing relevant at all", 0.1),
        ]
        results = reranker.rerank("cloud revenue", candidates, top_k=2)
        assert all(0.0 <= r.score <= 1.0 for r in results)

    def test_lexical_match_outranks_dense_only_match(self) -> None:
        reranker = HybridLexicalReranker()
        # Candidate A: perfect lexical match but weaker dense score.
        # Candidate B: strong dense score but no query terms.
        candidates = [
            _scored("totally unrelated prose without terms", 0.95, index=0),
            _scored("cloud revenue cloud revenue", 0.55, index=1),
        ]
        results = reranker.rerank("cloud revenue", candidates, top_k=2)
        assert results[0].chunk.text.startswith("cloud")

    def test_returns_top_k_only(self) -> None:
        reranker = HybridLexicalReranker()
        candidates = [_scored(f"text {i}", 0.5, index=i) for i in range(10)]
        assert len(reranker.rerank("text", candidates, top_k=3)) == 3

    def test_empty_candidates(self) -> None:
        assert HybridLexicalReranker().rerank("q", [], top_k=5) == []

    def test_deterministic(self) -> None:
        reranker = HybridLexicalReranker()
        candidates = [_scored("alpha beta", 0.6), _scored("beta gamma", 0.5)]
        first = [r.score for r in reranker.rerank("beta", candidates, top_k=2)]
        second = [r.score for r in reranker.rerank("beta", candidates, top_k=2)]
        assert first == second


class TestIdentityReranker:
    def test_preserves_order_and_scores(self) -> None:
        candidates = [_scored("a", 0.9), _scored("b", 0.8)]
        results = IdentityReranker().rerank("q", candidates, top_k=5)
        assert [r.score for r in results] == [0.9, 0.8]

    def test_truncates_to_top_k(self) -> None:
        candidates = [_scored(str(i), 1.0 - i * 0.1, index=i) for i in range(5)]
        assert len(IdentityReranker().rerank("q", candidates, top_k=2)) == 2


def test_describe_reranking_weights_sum_to_one() -> None:
    weights = describe_reranking()
    assert sum(weights.values()) == pytest.approx(1.0)
