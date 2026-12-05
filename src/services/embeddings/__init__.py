"""Embedding subsystem (OpenAI ``text-embedding-3-small``)."""

from services.embeddings.embedding_service import EmbeddingService, OpenAIEmbedder

__all__ = ["EmbeddingService", "OpenAIEmbedder"]
