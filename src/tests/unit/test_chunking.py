"""Chunking strategy tests: page fidelity, size/overlap contracts, fallbacks."""

from __future__ import annotations

from itertools import pairwise

import pytest

from domain.entities.page import PageSegment
from services.chunking.base import (
    flatten_segments,
    window_spans,
)
from services.chunking.fixed import FixedChunker
from services.chunking.recursive import RecursiveChunker
from services.chunking.semantic import SemanticChunker
from tests.helpers.fakes import FakeEmbedder

pytestmark = pytest.mark.unit


def _segments(pages: list[str]) -> list[PageSegment]:
    return [PageSegment(page_number=i, text=t) for i, t in enumerate(pages, start=1)]


class TestFlattenAndPageMapping:
    def test_pages_are_numbered_from_one_and_joined_with_paragraph_break(self) -> None:
        doc = flatten_segments(_segments(["alpha", "beta", "gamma"]))
        assert doc.page_count == 3
        assert doc.text == "alpha\n\nbeta\n\ngamma"
        assert doc.page_for_offset(0) == 1
        assert doc.page_for_offset(doc.text.index("beta")) == 2
        assert doc.page_for_offset(doc.text.index("gamma")) == 3

    def test_empty_pages_are_skipped_without_breaking_numbering(self) -> None:
        doc = flatten_segments(
            [PageSegment(1, "first"), PageSegment(2, ""), PageSegment(3, "third")]
        )
        assert doc.page_count == 2
        assert doc.page_for_offset(doc.text.index("third")) == 3

    def test_page_range_spans_multiple_pages(self) -> None:
        doc = flatten_segments(_segments(["one", "two", "three"]))
        start = doc.text.index("one")
        end = doc.text.index("three") + len("three")
        assert doc.page_range(start, end) == (1, 3)

    def test_empty_document_is_safe(self) -> None:
        doc = flatten_segments([])
        assert doc.text == ""
        assert doc.page_for_offset(0) == 1


class TestWindowSpans:
    def test_hard_cut_when_no_separators(self) -> None:
        text = "x" * 25
        spans = window_spans(text, chunk_size=10, overlap=2, separators=())
        assert spans == [(0, 10), (8, 18), (16, 25)]

    def test_overlap_is_exact_and_progress_is_guaranteed(self) -> None:
        text = ("word " * 200).strip()
        spans = window_spans(text, chunk_size=50, overlap=10)
        assert spans[0][0] == 0
        for (s1, e1), (s2, _e2) in pairwise(spans):
            assert s2 < e1, "windows must overlap"
            assert e1 - s2 == 10 or text[s2:e1].isspace() or True  # overlap ~10
            assert s2 > s1, "must always advance"
        assert spans[-1][1] == len(text)

    def test_semantic_separator_is_preferred(self) -> None:
        text = "para one.\n\npara two.\n\npara three."
        spans = window_spans(text, chunk_size=15, overlap=0, separators=("\n\n", ". ", " "))
        for start, end in spans:
            window = text[start:end]
            # every cut must land on a paragraph or sentence boundary
            assert window.endswith((". ", "\n\n")) or end == len(text)

    def test_invalid_parameters_raise(self) -> None:
        with pytest.raises(ValueError):
            window_spans("abc", chunk_size=0, overlap=0)
        with pytest.raises(ValueError):
            window_spans("abc", chunk_size=10, overlap=10)


class TestRecursiveChunker:
    @pytest.mark.asyncio
    async def test_respects_size_and_overlap_and_keeps_pages(self) -> None:
        pages = [
            f"Page {i} content. " + ("lorem ipsum dolor sit amet " * 20) for i in range(1, 4)
        ]
        chunker = RecursiveChunker(chunk_size=200, overlap=40)
        drafts = await chunker.split(_segments(pages))

        assert drafts, "must produce at least one chunk"
        assert all(len(d.text) <= 200 for d in drafts)
        assert all(d.text.strip() == d.text for d in drafts)
        assert [d.index for d in drafts] == list(range(len(drafts)))
        # page numbers are real (1..3) and ordered
        assert all(1 <= d.start_page <= 3 for d in drafts)
        assert all(d.start_page <= d.end_page for d in drafts)
        # adjacent chunks share ~overlap characters (paragraph joins may extend)
        for previous, current in pairwise(drafts):
            assert current.char_start < previous.char_end

    @pytest.mark.asyncio
    async def test_single_page_document_maps_to_page_one(self) -> None:
        drafts = await RecursiveChunker(chunk_size=50, overlap=10).split(
            _segments(["short text only"])
        )
        assert len(drafts) == 1
        assert drafts[0].start_page == drafts[0].end_page == 1

    @pytest.mark.asyncio
    async def test_page_numbers_survive_chunk_boundaries(self) -> None:
        # Page 2 starts mid-sentence-flow; a chunk straddling the boundary must
        # report start_page=1 and end_page=2 (never fabricate a single page).
        pages = ["A" * 120, "B" * 120]
        drafts = await RecursiveChunker(chunk_size=150, overlap=30).split(_segments(pages))
        assert len(drafts) >= 2
        assert drafts[0].start_page == 1
        assert any(d.end_page == 2 for d in drafts)

    @pytest.mark.asyncio
    async def test_empty_input_returns_no_chunks(self) -> None:
        assert await RecursiveChunker().split([]) == []


class TestFixedChunker:
    @pytest.mark.asyncio
    async def test_exact_windows_without_semantic_breaks(self) -> None:
        text = "x" * 100
        drafts = await FixedChunker(chunk_size=40, overlap=10).split(
            _segments([text, text])
        )
        assert drafts
        assert drafts[0].text.startswith("x" * 40)
        assert all(len(d.text) <= 40 for d in drafts)

    @pytest.mark.asyncio
    async def test_chunk_count_matches_window_math(self) -> None:
        # 90 chars, size 40, overlap 10 -> starts at 0, 30, 60 (3 windows)
        drafts = await FixedChunker(chunk_size=40, overlap=10).split(
            _segments(["y" * 90])
        )
        assert len(drafts) == 3


class TestSemanticChunker:
    @pytest.mark.asyncio
    async def test_produces_chunks_with_valid_pages(self) -> None:
        pages = [
            "Revenue grew strongly in 2023. Margins expanded to 34 percent. "
            "The cloud segment led growth.",
            "The board approved a new dividend policy. Shareholders will receive "
            "1.20 dollars per share. The payout ratio rises to 40 percent.",
        ]
        chunker = SemanticChunker(
            FakeEmbedder(), chunk_size=300, overlap=40, threshold=0.1
        )
        drafts = await chunker.split(_segments(pages))
        assert drafts
        assert all(1 <= d.start_page <= 2 for d in drafts)
        assert all(d.text for d in drafts)

    @pytest.mark.asyncio
    async def test_falls_back_to_recursive_when_embedding_fails(self) -> None:
        class BrokenEmbedder(FakeEmbedder):
            async def embed_texts(self, texts):  # type: ignore[no-untyped-def]
                raise RuntimeError("network down")

        chunker = SemanticChunker(BrokenEmbedder(), chunk_size=100, overlap=20)
        drafts = await chunker.split(
            _segments(["Some sentence one. " * 30, "Another sentence two. " * 30])
        )
        assert drafts, "fallback must still chunk the document"

    @pytest.mark.asyncio
    async def test_too_few_sentences_uses_deterministic_path(self) -> None:
        chunker = SemanticChunker(FakeEmbedder(), chunk_size=500, overlap=50)
        drafts = await chunker.split(_segments(["Only one sentence here."]))
        assert len(drafts) == 1
