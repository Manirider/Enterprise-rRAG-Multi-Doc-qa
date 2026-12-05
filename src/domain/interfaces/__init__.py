"""Domain interfaces (ports).

These ``Protocol`` definitions are the contracts that infrastructure adapters
must satisfy. Depending on protocols (not concrete classes) is what makes the
dependency arrows point inward: services depend on ``Embedder``/``VectorStore``,
never on ``OpenAIEmbedder``/``QdrantVectorStore``, so either can be swapped for
a fake in tests or replaced by a new vendor without touching business logic
(Dependency Inversion + Open/Closed).
"""

from domain.interfaces.embedder import Embedder
from domain.interfaces.llm import LLMClient, LLMResult, LLMStreamEvent
from domain.interfaces.parser import DocumentParser
from domain.interfaces.repositories import (
    DocumentRepository,
    MessageRepository,
    SessionRepository,
)
from domain.interfaces.reranker import Reranker
from domain.interfaces.vector_store import VectorStore

__all__ = [
    "DocumentParser",
    "DocumentRepository",
    "Embedder",
    "LLMClient",
    "LLMResult",
    "LLMStreamEvent",
    "MessageRepository",
    "Reranker",
    "SessionRepository",
    "VectorStore",
]
