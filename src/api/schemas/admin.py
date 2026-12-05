"""Health / jobs / admin DTOs."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from api.schemas.common import ApiModel
from api.schemas.documents import DocumentOut


class HealthResponse(ApiModel):
    status: str
    version: str
    uptime_seconds: float
    checks: dict[str, bool]


class JobOut(ApiModel):
    job_id: str
    status: str
    stage: str = "queued"
    processed: int = 0
    total: int = 0
    documents: list[DocumentOut] = Field(default_factory=list)
    error: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class StatsResponse(ApiModel):
    documents: int = 0
    chunks: int = 0
    sessions: int = 0
    messages: int = 0
    collections: int = 0
    vector_points: int = 0
    active_jobs: int = 0
    reranker: str = "none"
    chunking_strategy: str = "recursive"


class ResetCollectionResponse(ApiModel):
    success: bool = True
    recreated: bool = False
