"""Semantic chunking - embedding-similarity breakpoints.

How it works
------------
1. Split the flattened document into sentences (offset-tracked, so page
   attribution still works).
2. Embed every sentence (batched through the ``Embedder`` port).
3. Break between sentences whose *adjacent cosine similarity* drops below a
   threshold: the point where the topic changes.
4. Pack the resulting sections into chunks of ``chunk_size`` with ``overlap``
   (overlap is realised by starting the next chunk on a sentence that lies
   ~``overlap`` characters inside the previous one).
5. Any section larger than ``chunk_size`` is degraded to recursive splitting.

Cost/latency note: this strategy embeds *every sentence*, so ingestion is
roughly an order of magnitude more expensive than recursive splitting. It also
depends on the embedding model's geometry (thresholds do not transfer across
models). That - plus only marginal retrieval gains on clean, well-structured
documents - is why ``recursive`` remains the default (see ``docs/chunking.md``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from core.logging import get_logger
from domain.entities.page import PageSegment
from domain.interfaces.embedder import Embedder
from services.chunking.base import (
    BaseChunker,
    ChunkDraft,
    FlattenedDocument,
    build_drafts,
    flatten_segments,
    window_spans,
)
from services.chunking.recursive import RecursiveChunker

logger = get_logger(__name__)

_BOUNDARY_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """Character spans of sentences inside ``text`` (whitespace excluded)."""
    spans: list[tuple[int, int]] = []
    cursor = 0
    for match in _BOUNDARY_RE.finditer(text):
        end = match.start()
        if end > cursor:
            spans.append((cursor, end))
        cursor = match.end()
    if cursor < len(text):
        spans.append((cursor, len(text)))

    trimmed: list[tuple[int, int]] = []
    for start, end in spans:
        raw = text[start:end]
        leading = len(raw) - len(raw.lstrip())
        actual_start = start + leading
        actual_end = actual_start + len(raw.strip())
        if actual_end > actual_start:
            trimmed.append((actual_start, actual_end))
    return trimmed


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b, strict=False):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a**0.5 * norm_b**0.5)


class SemanticChunker(BaseChunker):
    name = "semantic"

    def __init__(
        self,
        embedder: Embedder,
        chunk_size: int = 1000,
        overlap: int = 200,
        threshold: float = 0.72,
    ) -> None:
        super().__init__(chunk_size, overlap)
        self._embedder = embedder
        self.threshold = threshold

    async def split(self, segments: Sequence[PageSegment]) -> list[ChunkDraft]:
        document = flatten_segments(segments)
        if not document.text:
            return []

        sentences = _sentence_spans(document.text)
        if len(sentences) < 3:
            # Too little signal: fall back to the deterministic strategy.
            return await RecursiveChunker(self.chunk_size, self.overlap).split(segments)

        try:
            vectors = await self._embedder.embed_texts(
                [document.text[s:e] for s, e in sentences]
            )
        except Exception as exc:
            logger.warning(
                "chunking.semantic_fallback",
                extra={"error": str(exc), "reason": "embedding_failed"},
            )
            return await RecursiveChunker(self.chunk_size, self.overlap).split(segments)

        if len(vectors) != len(sentences):  # pragma: no cover - contract guard
            logger.warning("chunking.semantic_fallback", extra={"reason": "vector_count"})
            return await RecursiveChunker(self.chunk_size, self.overlap).split(segments)

        spans = self._pack(document, sentences, vectors)
        return build_drafts(document, spans)

    # ------------------------------------------------------------------
    def _pack(
        self,
        document: FlattenedDocument,
        sentences: list[tuple[int, int]],
        vectors: list[list[float]],
    ) -> list[tuple[int, int]]:
        units = self._sections(sentences, vectors)
        starts = [s for s, _ in sentences]
        ends = [e for _, e in sentences]

        spans: list[tuple[int, int]] = []
        i = 0
        while i < len(units):
            # --- choose the start sentence (with overlap from previous chunk)
            if spans and self.overlap > 0:
                start_idx = units[i][0]
                acc = 0
                j = units[i - 1][1] - 1  # last sentence of previous chunk
                floor = _previous_start_index(spans, starts)
                while j >= 0 and acc < self.overlap and j >= floor:
                    acc += ends[j] - starts[j]
                    start_idx = j
                    j -= 1
            else:
                start_idx = units[i][0]

            # --- grow while units fit into chunk_size
            end_idx = units[i][1] - 1
            total = ends[units[i][1] - 1] - starts[units[i][0]]
            k = i + 1
            while k < len(units):
                unit = units[k]
                addition = ends[unit[1] - 1] - starts[unit[0]]
                if total + addition > self.chunk_size:
                    break
                total += addition
                end_idx = unit[1] - 1
                k += 1

            spans.append((starts[start_idx], ends[end_idx]))
            i = k if k > i else i + 1

        # Oversized sections (topic never changed for > chunk_size chars):
        # degrade to recursive windows inside that range.
        final: list[tuple[int, int]] = []
        for start, end in spans:
            if end - start <= self.chunk_size:
                final.append((start, end))
                continue
            local = window_spans(
                document.text[start:end], self.chunk_size, self.overlap
            )
            final.extend((start + s, start + e) for s, e in local)
        return final

    def _sections(
        self, sentences: list[tuple[int, int]], vectors: list[list[float]]
    ) -> list[tuple[int, int]]:
        """(start_idx, end_idx) sentence ranges split at similarity drops."""
        units: list[tuple[int, int]] = []
        section_start = 0
        for idx in range(1, len(sentences)):
            similarity = _cosine(vectors[idx - 1], vectors[idx])
            if similarity < self.threshold:
                units.append((section_start, idx))
                section_start = idx
        units.append((section_start, len(sentences)))
        return units


def _previous_start_index(spans: list[tuple[int, int]], starts: list[int]) -> int:
    """Sentence index at which the previous emitted span started (overlap floor)."""
    previous = spans[-1][0]
    for idx, value in enumerate(starts):
        if value == previous:
            return idx
    return 0
