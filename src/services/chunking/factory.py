"""Chunker factory - strategy selection lives in one place."""

from __future__ import annotations

from core.config import Settings
from core.logging import get_logger
from domain.interfaces.embedder import Embedder
from services.chunking.base import BaseChunker
from services.chunking.fixed import FixedChunker
from services.chunking.recursive import RecursiveChunker
from services.chunking.semantic import SemanticChunker

logger = get_logger(__name__)


def create_chunker(settings: Settings, embedder: Embedder | None = None) -> BaseChunker:
    """Build the configured chunking strategy.

    ``semantic`` requires an embedder; if it is not available we degrade to
    ``recursive`` with a warning instead of failing the whole ingestion path.
    """
    strategy = settings.CHUNKING_STRATEGY

    if strategy == "fixed":
        return FixedChunker(settings.CHUNK_SIZE, settings.CHUNK_OVERLAP)

    if strategy == "semantic":
        if embedder is None:
            logger.warning(
                "chunking.strategy_degraded",
                extra={"requested": "semantic", "fallback": "recursive"},
            )
            return RecursiveChunker(settings.CHUNK_SIZE, settings.CHUNK_OVERLAP)
        return SemanticChunker(
            embedder,
            chunk_size=settings.CHUNK_SIZE,
            overlap=settings.CHUNK_OVERLAP,
            threshold=settings.SEMANTIC_BREAKPOINT_THRESHOLD,
        )

    return RecursiveChunker(settings.CHUNK_SIZE, settings.CHUNK_OVERLAP)
