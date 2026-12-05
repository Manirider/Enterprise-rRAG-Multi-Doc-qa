"""Domain entities.

Pure Python dataclasses - no ORM, no pydantic, no FastAPI. The domain layer is
the innermost ring of the clean architecture: it must be importable and
testable with zero infrastructure dependencies. Mapping to/from SQLAlchemy
models and API DTOs happens at the edges (repositories and schemas).
"""

from domain.entities.chunk import TextChunk
from domain.entities.citation import Citation
from domain.entities.document import Document, DocumentStatus
from domain.entities.message import Message, MessageRole
from domain.entities.page import PageSegment
from domain.entities.retrieval import ScoredChunk
from domain.entities.session import Session

__all__ = [
    "Citation",
    "Document",
    "DocumentStatus",
    "Message",
    "MessageRole",
    "PageSegment",
    "ScoredChunk",
    "Session",
    "TextChunk",
]
