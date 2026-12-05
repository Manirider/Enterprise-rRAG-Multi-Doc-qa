"""Chunking strategies.

See ``docs/chunking.md`` for the comparison of fixed vs. recursive vs.
semantic approaches and why recursive is the default.
"""

from services.chunking.base import (
    DEFAULT_SEPARATORS,
    ChunkDraft,
    FlattenedDocument,
    PageSpan,
    build_drafts,
    flatten_segments,
    window_spans,
)
from services.chunking.factory import create_chunker
from services.chunking.fixed import FixedChunker
from services.chunking.recursive import RecursiveChunker
from services.chunking.semantic import SemanticChunker

__all__ = [
    "DEFAULT_SEPARATORS",
    "ChunkDraft",
    "FixedChunker",
    "FlattenedDocument",
    "PageSpan",
    "RecursiveChunker",
    "SemanticChunker",
    "build_drafts",
    "create_chunker",
    "flatten_segments",
    "window_spans",
]
