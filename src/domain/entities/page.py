"""Parsed page segment - output of the document parsers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PageSegment:
    """Text extracted from one physical page of a source document.

    Parsers emit a list of these in reading order; the chunker flattens them
    while recording character offsets so every chunk can answer "which page am I
    from?" without re-parsing the file.
    """

    page_number: int  # 1-based physical page number
    text: str

    @property
    def char_length(self) -> int:
        return len(self.text)
