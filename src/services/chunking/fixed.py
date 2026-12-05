"""Fixed-size chunking (baseline strategy).

Splits at exact character boundaries: window = ``chunk_size``, step =
``chunk_size - overlap``. No semantic awareness - a sentence, table row or
heading can be cut in half.

Why it exists: it is the control group for the strategy comparison
(``docs/chunking.md``) and a useful fallback when semantics must be ignored
(e.g. log lines, CSV-ish text).
"""

from __future__ import annotations

from collections.abc import Sequence

from domain.entities.page import PageSegment
from services.chunking.base import (
    BaseChunker,
    ChunkDraft,
    build_drafts,
    flatten_segments,
    window_spans,
)


class FixedChunker(BaseChunker):
    name = "fixed"

    async def split(self, segments: Sequence[PageSegment]) -> list[ChunkDraft]:
        document = flatten_segments(segments)
        # No separators -> pure character windows.
        spans = window_spans(document.text, self.chunk_size, self.overlap, separators=())
        return build_drafts(document, spans)
