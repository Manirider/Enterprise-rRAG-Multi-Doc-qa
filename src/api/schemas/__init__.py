"""API schemas (presentation-layer DTOs).

Pydantic models define the *wire contract*: they validate inbound payloads and
serialize outbound responses. Domain entities never leak into this layer - the
explicit mapping keeps the API free to evolve independently of the domain.
"""

from api.schemas.admin import (
    HealthResponse,
    JobOut,
    ResetCollectionResponse,
    StatsResponse,
)
from api.schemas.chat import (
    ChatRequest,
    ChatResponse,
    CitationOut,
    UsageOut,
    VerificationOut,
)
from api.schemas.common import ErrorBody, SuccessResponse
from api.schemas.documents import (
    ChunkListResponse,
    ChunkOut,
    DeleteDocumentResponse,
    DocumentListResponse,
    DocumentOut,
    UploadResponse,
)
from api.schemas.sessions import (
    DeleteSessionResponse,
    MessageListResponse,
    MessageOut,
    SessionCreateRequest,
    SessionListResponse,
    SessionOut,
    SessionResponse,
)

__all__ = [
    "ChatRequest",
    "ChatResponse",
    "ChunkListResponse",
    "ChunkOut",
    "CitationOut",
    "DeleteDocumentResponse",
    "DeleteSessionResponse",
    "DocumentListResponse",
    "DocumentOut",
    "ErrorBody",
    "HealthResponse",
    "JobOut",
    "MessageListResponse",
    "MessageOut",
    "ResetCollectionResponse",
    "SessionCreateRequest",
    "SessionListResponse",
    "SessionOut",
    "SessionResponse",
    "StatsResponse",
    "SuccessResponse",
    "UploadResponse",
    "UsageOut",
    "VerificationOut",
]
