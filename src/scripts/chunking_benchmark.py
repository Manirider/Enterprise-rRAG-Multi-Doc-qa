"""Chunking strategy comparison - produces the numbers quoted in docs/chunking.md.

Measures, for each strategy over the same document:

* chunks produced and mean chunk length
* "clean boundary" rate - fraction of chunks that end on a sentence/paragraph
  boundary (a chunk cut mid-sentence hurts retrieval precision because the
  embedding then mixes two topics)
* overlap fidelity - how much of each chunk's text is repeated in its
  predecessor (the mechanism that keeps a question crossing a boundary
  retrievable)
* wall-clock cost per page of input

Usage:  python src/scripts/chunking_benchmark.py [--pages 12]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from itertools import pairwise
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.config import Settings
from domain.entities.page import PageSegment
from services.chunking.factory import create_chunker
from tests.helpers.factories import sample_report_pages
from tests.helpers.fakes import FakeEmbedder

_SENTENCE_END = ".!?"


def _make_segments(pages: int) -> list[PageSegment]:
    """Build ~3k-char pages (typical report density) from the sample corpus."""
    base = sample_report_pages()
    fillers = (
        "Operating cash flow remained healthy throughout the period, "
        "funding continued investment in platform engineering and customer "
        "success. Management reaffirmed its commitment to disciplined capital "
        "allocation and expects free cash flow conversion above 90 percent.",
        "The platform team shipped self-serve ingestion, reducing average "
        "document turnaround from four hours to eleven minutes. Support volume "
        "for manual re-indexing tickets fell by 72 percent quarter over quarter.",
    )
    segments: list[PageSegment] = []
    for index in range(pages):
        text = base[index % len(base)]
        # Repeat with alternating topics until the page has realistic density
        # (a real PDF page holds far more text than the three sample paragraphs).
        step = 0
        while len(text) < 3000:
            # Topics run for a few repetitions (like real sections) before
            # switching, so semantic chunking has realistic breakpoints.
            text = f"{text}\n\n{fillers[(step // 4 + index) % len(fillers)]}"
            step += 1
        segments.append(PageSegment(page_number=index + 1, text=text))
    return segments


def _clean_boundary_rate(chunks: list) -> int:
    if not chunks:
        return 0
    clean = sum(
        1
        for chunk in chunks
        if chunk.text.rstrip()[-1:] in _SENTENCE_END or chunk.text.rstrip().endswith("\n")
    )
    return round(100 * clean / len(chunks))


def _mean_length(chunks: list) -> int:
    return round(sum(len(c.text) for c in chunks) / len(chunks)) if chunks else 0


def _overlap_fidelity(chunks: list) -> int:
    """How often a chunk shares >=50% of its text with the previous chunk."""
    if len(chunks) < 2:
        return 0
    hits = 0
    for previous, current in pairwise(chunks):
        tail = previous.text[-200:]
        if tail and tail in current.text:
            hits += 1
    return round(100 * hits / (len(chunks) - 1))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pages", type=int, default=12)
    args = parser.parse_args()

    settings = Settings(
        ENVIRONMENT="test",
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        OPENAI_API_KEY="test-key",
        QDRANT_URL="http://qdrant.invalid:6333",
        CHUNK_SIZE=1000,
        CHUNK_OVERLAP=200,
    )
    segments = _make_segments(args.pages)
    total_chars = sum(len(s.text) for s in segments)
    embedder = FakeEmbedder()

    header = (
        f"{'strategy':<12} {'chunks':>7} {'mean len':>9} {'clean end':>10} "
        f"{'overlap':>8} {'ms/page':>9}"
    )
    print(f"document: {args.pages} pages, {total_chars} chars, "
          f"chunk_size=1000 overlap=200")
    print(header)
    print("-" * len(header))

    for strategy in ("fixed", "recursive", "semantic"):
        settings.CHUNKING_STRATEGY = strategy
        chunker = create_chunker(settings, embedder)

        started = time.perf_counter()
        chunks = await chunker.split(segments)
        elapsed_ms = (time.perf_counter() - started) * 1000

        print(
            f"{strategy:<12} {len(chunks):>7} {_mean_length(chunks):>9} "
            f"{_clean_boundary_rate(chunks):>9}% {_overlap_fidelity(chunks):>7}% "
            f"{elapsed_ms / args.pages:>9.1f}"
        )

    print(
        "\n'clean end'  = chunks finishing on a sentence/paragraph boundary "
        "(higher is better)\n"
        "'overlap'    = chunks whose text is shared with their predecessor "
        "(mechanism behind cross-boundary recall)\n"
        "'ms/page'    = wall-clock splitting cost (semantic also pays an "
        "embedding call per sentence in production)"
    )


if __name__ == "__main__":
    asyncio.run(main())
