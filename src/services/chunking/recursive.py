"""Recursive character text splitter (default strategy).

Walks separators from most to least semantic (``\\n\\n`` -> ``\\n`` -> sentence
punctuation -> words -> characters) while honouring ``chunk_size`` and exact
``overlap``. This is the strategy recommended in ``docs/chunking.md``: it keeps
paragraphs/sentences intact (which materially improves retrieval precision over
fixed windows) at O(n) cost, unlike semantic chunking which needs an embedding
pass over every sentence.
"""

from __future__ import annotations

from collections.abc import Sequence

from domain.entities.page import PageSegment
from services.chunking.base import (
    DEFAULT_SEPARATORS,
    BaseChunker,
    ChunkDraft,
    build_drafts,
    flatten_segments,
    window_spans,
)


class RecursiveChunker(BaseChunker):
    name = "recursive"

    def __init__(
        self,
        chunk_size: int = 1000,
        overlap: int = 200,
        separators: Sequence[str] | None = None,
    ) -> None:
        super().__init__(chunk_size, overlap)
        self.separators = tuple(separators) if separators else DEFAULT_SEPARATORS

    async def split(self, segments: Sequence[PageSegment]) -> list[ChunkDraft]:
        document = flatten_segments(segments)
        spans = window_spans(
            document.text,
            self.chunk_size,
            self.overlap,
            self.separators,
        )
        return build_drafts(document, spans)
