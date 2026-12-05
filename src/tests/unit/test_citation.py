"""Citation service: layered JSON parsing, citation validation, grounding."""

from __future__ import annotations

import pytest

from core.config import Settings
from core.exceptions import LLMFormatError
from domain.entities.chunk import TextChunk
from domain.entities.retrieval import ScoredChunk
from services.citation.citation_service import CitationService, ContextBlock

pytestmark = pytest.mark.unit


def _chunk(text: str, *, filename: str = "report.pdf", page: int = 1) -> TextChunk:
    from uuid import uuid4

    doc_id = uuid4()
    return TextChunk(
        id=f"{doc_id}-0",
        document_id=doc_id,
        filename=filename,
        text=text,
        chunk_index=0,
        page_number=page,
        start_page=page,
        end_page=page,
        upload_date=None,
        token_count=10,
        char_start=0,
        char_end=len(text),
        metadata={},
    )


def _blocks(*texts: str) -> list[ContextBlock]:
    return [
        ContextBlock(
            index=i,
            chunk=ScoredChunk(chunk=_chunk(text), score=0.9 - i * 0.1),
        )
        for i, text in enumerate(texts, start=1)
    ]


@pytest.fixture
def service() -> CitationService:
    return CitationService(Settings(ENVIRONMENT="test", SCORE_THRESHOLD=0.75))


class TestParseResponse:
    def test_exact_json(self, service: CitationService) -> None:
        parsed = service.parse_response('{"answer": "4.2 billion", "citations": [1, 2]}')
        assert parsed["answer"] == "4.2 billion"
        assert parsed["citations"] == [1, 2]
        assert parsed["repaired"] is False

    def test_fenced_json(self, service: CitationService) -> None:
        parsed = service.parse_response(
            '```json\n{"answer": "yes", "citations": [1]}\n```'
        )
        assert parsed["answer"] == "yes"

    def test_json_with_surrounding_prose(self, service: CitationService) -> None:
        parsed = service.parse_response(
            'Sure! Here is the answer: {"answer": "ok", "citations": []} Done.'
        )
        assert parsed["answer"] == "ok"

    def test_citations_may_be_strings(self, service: CitationService) -> None:
        parsed = service.parse_response('{"answer": "a", "citations": ["1", "2"]}')
        assert parsed["citations"] == [1, 2]

    def test_missing_citations_defaults_empty(self, service: CitationService) -> None:
        parsed = service.parse_response('{"answer": "a"}')
        assert parsed["citations"] == []

    def test_alternative_answer_key(self, service: CitationService) -> None:
        parsed = service.parse_response('{"result": "from alt key", "citations": []}')
        assert parsed["answer"] == "from alt key"

    def test_regex_fallback_recovers_answer(self, service: CitationService) -> None:
        # Malformed JSON (trailing comma) but the fields are readable.
        parsed = service.parse_response('{"answer": "rescued", "citations": [1,],}')
        assert parsed["answer"] == "rescued"
        assert parsed["citations"] == [1]
        assert parsed["repaired"] is True

    def test_empty_response_raises(self, service: CitationService) -> None:
        with pytest.raises(LLMFormatError):
            service.parse_response("   ")

    def test_garbage_raises(self, service: CitationService) -> None:
        with pytest.raises(LLMFormatError):
            service.parse_response("I could not comply with the format.")

    def test_missing_answer_field_raises(self, service: CitationService) -> None:
        with pytest.raises(LLMFormatError):
            service.parse_response('{"citations": [1]}')


class TestToCitations:
    def test_maps_valid_indices(self, service: CitationService) -> None:
        blocks = _blocks("alpha text", "beta text")
        citations = service.to_citations([1, 2], blocks)
        assert len(citations) == 2
        assert citations[0].document_name == "report.pdf"
        assert citations[0].page_number == 1

    def test_drops_unknown_indices(self, service: CitationService) -> None:
        blocks = _blocks("alpha")
        citations = service.to_citations([1, 99], blocks)
        assert len(citations) == 1

    def test_deduplicates(self, service: CitationService) -> None:
        blocks = _blocks("alpha")
        assert len(service.to_citations([1, 1, 1], blocks)) == 1

    def test_empty_indices(self, service: CitationService) -> None:
        assert service.to_citations([], _blocks("alpha")) == []


class TestGrounding:
    def test_fully_grounded_answer(self, service: CitationService) -> None:
        blocks = _blocks("Total revenue reached 4.2 billion dollars in 2023.")
        score = service.grounding_score(
            "Total revenue reached 4.2 billion dollars in 2023.", blocks
        )
        assert score == pytest.approx(1.0)

    def test_hallucinated_answer_scores_low(self, service: CitationService) -> None:
        blocks = _blocks("Total revenue reached 4.2 billion dollars in 2023.")
        score = service.grounding_score(
            "The chairman resigned following the accounting scandal in Tokyo.", blocks
        )
        assert score < 0.35

    def test_empty_blocks_score_zero(self, service: CitationService) -> None:
        assert service.grounding_score("anything", []) == 0.0

    def test_stopword_only_answer_scores_zero(self, service: CitationService) -> None:
        assert service.grounding_score("the and of to", _blocks("text here")) == 0.0

    def test_verify_passes_above_threshold(self, service: CitationService) -> None:
        blocks = _blocks("Cloud services grew 27 percent in 2023.")
        result = service.verify("Cloud services grew 27 percent in 2023.", blocks)
        assert result.passed is True
        assert result.score >= 0.35

    def test_verify_fails_below_threshold(self, service: CitationService) -> None:
        blocks = _blocks("Cloud services grew 27 percent in 2023.")
        result = service.verify("Unicorns managed the lunar helium trade.", blocks)
        assert result.passed is False
        assert "grounding" in result.reason


class TestContextRendering:
    def test_blocks_are_numbered(self, service: CitationService) -> None:
        blocks = _blocks("first", "second")
        rendered = service.render_context(blocks)
        assert "[1]" in rendered
        assert "[2]" in rendered

    def test_empty_blocks_message(self, service: CitationService) -> None:
        assert "no relevant excerpts" in service.render_context([])

    def test_indices_are_one_based(self, service: CitationService) -> None:
        blocks = service.build_blocks(
            [ScoredChunk(chunk=_chunk("x"), score=0.5)]
        )
        assert blocks[0].index == 1
