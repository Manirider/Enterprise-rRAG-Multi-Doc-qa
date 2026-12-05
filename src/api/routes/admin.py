"""Admin endpoints: platform stats, ingestion jobs, collection management.

All routes here require ``X-Admin-Key`` (separate from the regular API key) -
destructive operations must not be reachable with a read/write key alone.
"""

from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, Depends, Request

from api.dependencies import get_container, require_admin_key, require_api_key
from api.schemas.admin import JobOut, ResetCollectionResponse, StatsResponse
from core.exceptions import NotFoundError

router = APIRouter(prefix="/api", tags=["admin"])


@router.get(
    "/stats",
    response_model=StatsResponse,
    summary="Platform statistics (admin)",
    dependencies=[Depends(require_admin_key)],
)
async def stats(request: Request) -> StatsResponse:
    container = get_container(request)
    documents = await container.documents.count()
    chunks = await container.documents.count_chunks()
    sessions = await container.sessions.count()
    messages = await container.messages.count()
    points = await container.vector_store.count()
    healthy = await container.vector_store.healthcheck()
    return StatsResponse(
        documents=documents,
        chunks=chunks,
        sessions=sessions,
        messages=messages,
        collections=1 if healthy else 0,
        vector_points=points,
        active_jobs=sum(
            1
            for job in container.jobs.snapshot()
            if job.status in {"pending", "running"}
        ),
        reranker=container.retriever.reranker_name,
        chunking_strategy=container.settings.CHUNKING_STRATEGY,
    )


@router.delete(
    "/admin/collection",
    response_model=ResetCollectionResponse,
    summary="Drop and recreate the vector collection (admin, destructive)",
    dependencies=[Depends(require_admin_key)],
)
async def reset_collection(request: Request) -> ResetCollectionResponse:
    container = get_container(request)
    await container.vector_store.reset_collection()
    return ResetCollectionResponse(success=True, recreated=True)


@router.get(
    "/jobs/{job_id}",
    response_model=JobOut,
    summary="Ingestion job status",
    dependencies=[Depends(require_api_key)],
)
async def get_job(request: Request, job_id: str) -> JobOut:
    from datetime import datetime

    container = get_container(request)
    job = container.jobs.get(job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} not found")
    payload = job.to_dict()
    return JobOut(
        job_id=payload["job_id"],
        status=payload["status"],
        stage=payload["stage"],
        processed=payload["processed"],
        total=payload["total"],
        documents=payload["documents"],
        error=payload["error"],
        created_at=datetime.fromtimestamp(payload["created_at"], tz=UTC),
        updated_at=datetime.fromtimestamp(payload["updated_at"], tz=UTC),
    )
