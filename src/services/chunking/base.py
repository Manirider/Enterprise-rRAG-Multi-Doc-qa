"""Chunking primitives shared by every strategy.

Key ideas
---------
1. **Flatten once, map back always.** Page segments are concatenated into one
   string while recording a ``(page, start, end)`` span per page. Every chunk is
   a character range of that string, so page attribution is a binary search -
   never a guess, never a re-parse.
2. **Windowed splitting with semantic separators.** ``window_spans`` walks the
   text in ``chunk_size`` windows and chooses the *last* occurrence of the most
   semantic separator that still fills a reasonable fraction of the window
   (paragraph > sentence > clause > word > character). This keeps chunks full
   *and* boundary-aware, and the ``overlap`` parameter is honored exactly:
   the next window starts ``overlap`` characters before the previous cut.
3. Strategies only differ in *how they produce spans*; converting spans into
   ``ChunkDraft``s (page ranges, whitespace trimming, indices) is shared.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

from domain.entities.page import PageSegment

# Most -> least semantic. "" forces a hard character cut (last resort).
DEFAULT_SEPARATORS: tuple[str, ...] = ("\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ", "")

# A split must fill at least this fraction of the window to be preferred.
MIN_FILL_RATIO = 0.4


@dataclass(frozen=True, slots=True)
class PageSpan:
    """Character range of one physical page inside the flattened document."""

    page_number: int
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class FlattenedDocument:
    """Flattened text + page map for O(log P) page attribution."""

    text: str
    spans: tuple[PageSpan, ...]

    @property
    def page_count(self) -> int:
        return len(self.spans)

    def page_for_offset(self, offset: int) -> int:
        """1-based page containing ``offset`` (clamped into valid range)."""
        if not self.spans:
            return 1
        starts = [s.start for s in self.spans]
        idx = bisect_right(starts, offset) - 1
        idx = max(0, min(idx, len(self.spans) - 1))
        return self.spans[idx].page_number

    def page_range(self, start: int, end: int) -> tuple[int, int]:
        """(start_page, end_page) for a [start, end) character range."""
        first = self.page_for_offset(start)
        last = self.page_for_offset(max(start, end - 1))
        return first, max(first, last)


@dataclass(slots=True)
class ChunkDraft:
    """Intermediate chunk produced by a strategy (document-agnostic)."""

    text: str
    start_page: int
    end_page: int
    char_start: int
    char_end: int
    index: int = 0

    @property
    def page_number(self) -> int:
        """Primary citation page: where the chunk begins."""
        return self.start_page


def flatten_segments(segments: Sequence[PageSegment]) -> FlattenedDocument:
    """Concatenate page segments with a paragraph break between pages.

    The ``\\n\\n`` join is deliberate: it gives the splitter a natural semantic
    boundary at page edges, which keeps most chunks confined to a single page -
    better citation precision.
    """
    parts: list[str] = []
    spans: list[PageSpan] = []
    cursor = 0
    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        if parts:
            parts.append("\n\n")
            cursor += 2
        start = cursor
        parts.append(text)
        cursor += len(text)
        spans.append(PageSpan(page_number=segment.page_number, start=start, end=cursor))
    if not spans:
        return FlattenedDocument(text="", spans=())
    return FlattenedDocument(text="".join(parts), spans=tuple(spans))


def _last_occurrence(text: str, separator: str, start: int, end: int) -> int | None:
    """Index *after* the last ``separator`` inside [start, end), or None.

    The separator is kept on the left chunk so paragraphs/sentences stay whole.
    """
    if not separator:
        return None
    idx = text.rfind(separator, start, end)
    if idx < 0:
        return None
    pos = idx + len(separator)
    if pos <= start:
        return None
    return pos


def window_spans(
    text: str,
    chunk_size: int,
    overlap: int,
    separators: Sequence[str] = DEFAULT_SEPARATORS,
    *,
    min_fill_ratio: float = MIN_FILL_RATIO,
) -> list[tuple[int, int]]:
    """Split ``text`` into ``[start, end)`` spans honouring size and overlap.

    Two-pass split-point selection per window:

    1. **Preferred separators** (most semantic first) - accepted only when they
       fill at least ``min_fill_ratio`` of the window, so a stray early newline
       cannot shatter a chunk into a stub.
    2. **Any separator** - the *latest* boundary available, maximizing fill.

    If neither yields a boundary, the window is hard-cut (character-level).
    The next window starts ``overlap`` characters before the cut, skipping
    whitespace inside the overlap region, and always makes forward progress.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must satisfy 0 <= overlap < chunk_size")

    n = len(text)
    if n == 0:
        return []

    min_target = max(1, int(chunk_size * min_fill_ratio))
    spans: list[tuple[int, int]] = []
    start = 0

    while start < n:
        end = min(start + chunk_size, n)
        if end >= n:
            spans.append((start, n))
            break

        # Pass 1: best separator that still fills the window decently.
        split_pos: int | None = None
        for separator in separators:
            pos = _last_occurrence(text, separator, start, end)
            if pos is not None and (pos - start) >= min_target:
                split_pos = pos
                break

        # Pass 2: any separator, latest possible cut.
        if split_pos is None:
            best: int | None = None
            for separator in separators:
                pos = _last_occurrence(text, separator, start, end)
                if pos is not None and (best is None or pos > best):
                    best = pos
            split_pos = best

        # Pass 3: no semantic boundary at all -> hard cut.
        if split_pos is None or split_pos <= start:
            split_pos = end

        spans.append((start, split_pos))

        next_start = max(start + 1, split_pos - overlap)
        if next_start < split_pos:
            while next_start < split_pos and text[next_start].isspace():
                next_start += 1
        start = next_start

    return spans


def build_drafts(document: FlattenedDocument, spans: Sequence[tuple[int, int]]) -> list[ChunkDraft]:
    """Convert character spans into whitespace-trimmed, page-aware drafts."""
    drafts: list[ChunkDraft] = []
    for raw_start, raw_end in spans:
        raw = document.text[raw_start:raw_end]
        if not raw.strip():
            continue
        leading = len(raw) - len(raw.lstrip())
        actual_start = raw_start + leading
        actual_end = actual_start + len(raw.lstrip().rstrip())
        if actual_end <= actual_start:
            continue
        start_page, end_page = document.page_range(actual_start, actual_end)
        drafts.append(
            ChunkDraft(
                text=document.text[actual_start:actual_end],
                start_page=start_page,
                end_page=end_page,
                char_start=actual_start,
                char_end=actual_end,
                index=len(drafts),
            )
        )
    return drafts


class BaseChunker:
    """Common state/helpers for concrete strategies."""

    name: str = "base"

    def __init__(self, chunk_size: int = 1000, overlap: int = 200) -> None:
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")
        if overlap < 0 or overlap >= chunk_size:
            raise ValueError("overlap must satisfy 0 <= overlap < chunk_size")
        self.chunk_size = chunk_size
        self.overlap = overlap

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"{type(self).__name__}(chunk_size={self.chunk_size}, overlap={self.overlap})"
