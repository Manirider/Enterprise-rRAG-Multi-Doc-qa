"""Upload / document DTOs."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import Field

from api.schemas.common import ApiModel


class DocumentOut(ApiModel):
    id: UUID
    filename: str
    file_type: str
    upload_date: datetime
    chunk_count: int = 0
    page_count: int = 0
    size_bytes: int = 0
    status: str = "ready"
    error: str | None = None


class UploadResponse(ApiModel):
    success: bool = True
    documents_processed: int = 0
    documents: list[DocumentOut] = Field(default_factory=list)
    job_id: str | None = None


class DocumentListResponse(ApiModel):
    documents: list[DocumentOut]


class DocumentDetailResponse(ApiModel):
    document: DocumentOut


class ChunkOut(ApiModel):
    chunk_id: str
    page_number: int
    start_page: int
    end_page: int
    chunk_index: int
    text: str
    token_count: int = 0


class ChunkListResponse(ApiModel):
    chunks: list[ChunkOut]


class DeleteDocumentResponse(ApiModel):
    success: bool = True
    deleted_vectors: int = 0


class DeleteDocumentsResponse(ApiModel):
    success: bool = True
    deleted_documents: int = 0
