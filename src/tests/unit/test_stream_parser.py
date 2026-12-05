"""Incremental JSON answer parser used by the streaming endpoint."""

from __future__ import annotations

import json

import pytest

from services.citation.citation_service import CitationService
from services.llm.stream_parser import JsonAnswerStreamParser

pytestmark = pytest.mark.unit


def _feed(parser: JsonAnswerStreamParser, text: str, size: int = 5) -> str:
    out = []
    for index in range(0, len(text), size):
        out.append(parser.feed(text[index : index + size]))
    return "".join(out)


class TestJsonAnswerStreamParser:
    def test_extracts_answer_text(self) -> None:
        parser = JsonAnswerStreamParser()
        raw = json.dumps({"answer": "Total revenue was 4.2 billion.", "citations": [1]})
        assert _feed(parser, raw) == "Total revenue was 4.2 billion."
        assert parser.finished is True

    def test_handles_escapes_straddling_chunks(self) -> None:
        parser = JsonAnswerStreamParser()
        # Feed one character at a time so \" splits across calls.
        raw = '{"answer": "line1\\nline2 \\"quoted\\" end", "citations": []}'
        text = "".join(parser.feed(char) for char in raw)
        assert text == 'line1\nline2 "quoted" end'

    def test_handles_unicode_escapes(self) -> None:
        parser = JsonAnswerStreamParser()
        raw = '{"answer": "caf\\u00e9 42", "citations": []}'
        text = "".join(parser.feed(c) for c in raw)
        assert text == "café 42"

    def test_no_output_before_answer_key(self) -> None:
        parser = JsonAnswerStreamParser()
        assert parser.feed('{"citations": [1], ') == ""
        assert parser.feed('"answer": "hi"}') == "hi"
        assert parser.finished

    def test_key_split_across_chunks(self) -> None:
        parser = JsonAnswerStreamParser()
        out = ""
        for chunk in ['{"ans', 'wer": "spl', 'it key"}']:
            out += parser.feed(chunk)
        assert out == "split key"
        assert parser.finished

    def test_empty_delta_is_noop(self) -> None:
        parser = JsonAnswerStreamParser()
        assert parser.feed("") == ""

    def test_feed_after_finished_is_ignored(self) -> None:
        parser = JsonAnswerStreamParser()
        parser.feed('{"answer": "done", "citations": []}')
        assert parser.feed('{"answer": "more"}') == ""

    def test_finalize_reuses_shared_parser(self) -> None:
        service = CitationService()
        parser = JsonAnswerStreamParser()
        raw = json.dumps({"answer": "final", "citations": [1]})
        _feed(parser, raw)
        parsed = parser.finalize(raw, service)
        assert parsed["answer"] == "final"
        assert parsed["citations"] == [1]

    @pytest.mark.parametrize(
        "payload",
        [
            {"answer": "plain", "citations": []},
            {"answer": "with 'single' quotes", "citations": [1]},
            {"answer": "tab\there", "citations": []},
            {"answer": "", "citations": []},
        ],
    )
    def test_various_payloads(self, payload: dict) -> None:
        parser = JsonAnswerStreamParser()
        raw = json.dumps(payload)
        streamed = _feed(parser, raw, size=3)
        assert streamed == payload["answer"]
