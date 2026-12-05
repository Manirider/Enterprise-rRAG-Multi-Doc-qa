"""Upload & document management endpoints.

Upload semantics
----------------
* Every file is validated (extension + magic bytes + size) **before** any
  processing starts; a single invalid file rejects the batch with a per-file
  report (no partial surprises).
* Processing then runs file-by-file; if a file fails at parse/embed time it is
  recorded in the job (``errors``) and the remaining files continue - so one
  corrupted PDF never blocks four good ones.
  If *nothing* succeeds, the first typed error is re-raised (proper 4xx).
* ``background=true`` returns ``202``-style payload with a ``job_id``; clients
  poll ``GET /api/jobs/{id}`` or subscribe to ``/ws/jobs``.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile

from api.dependencies import Container, get_container, require_api_key
from api.schemas.documents import (
    ChunkListResponse,
    ChunkOut,
    DeleteDocumentResponse,
    DocumentDetailResponse,
    DocumentListResponse,
    DocumentOut,
    UploadResponse,
)
from core.exceptions import (
    AppError,
    FileTooLargeError,
    IngestionError,
    NotFoundError,
)
from core.logging import get_logger
from services.ingestion.jobs import IngestionJob
from services.ingestion.validators import validate_files

logger = get_logger(__name__)

router = APIRouter(
    prefix="/api",
    tags=["documents"],
    dependencies=[Depends(require_api_key)],
)


def _document_out(document: object) -> DocumentOut:
    return DocumentOut(
        id=document.id,  # type: ignore[attr-defined]
        filename=document.filename,  # type: ignore[attr-defined]
        file_type=document.file_type,  # type: ignore[attr-defined]
        upload_date=document.upload_date,  # type: ignore[attr-defined]
        chunk_count=document.chunk_count,  # type: ignore[attr-defined]
        page_count=document.page_count,  # type: ignore[attr-defined]
        size_bytes=document.size_bytes,  # type: ignore[attr-defined]
        status=str(document.status),  # type: ignore[attr-defined]
        error=document.error,  # type: ignore[attr-defined]
    )


@router.post(
    "/upload",
    response_model=UploadResponse,
    status_code=200,
    summary="Upload PDF/DOCX files and ingest them into the index",
)
async def upload(
    request: Request,
    files: list[UploadFile] = File(..., description="One or more .pdf/.docx files"),
    background: bool = Query(
        False, description="Run ingestion asynchronously and return a job_id"
    ),
) -> UploadResponse:
    container: Container = get_container(request)
    settings = container.settings
    read_limit = settings.max_file_size_bytes + 1  # +1 to detect overflow cheaply

    raw: list[tuple[str, str | None, bytes]] = []
    for upload_file in files:
        data = await upload_file.read(read_limit)
        if len(data) > settings.max_file_size_bytes:
            raise FileTooLargeError(
                f"'{upload_file.filename}' exceeds the "
                f"{settings.MAX_FILE_SIZE_MB} MB limit",
                details={"max_bytes": settings.max_file_size_bytes},
            )
        raw.append((upload_file.filename or "", upload_file.content_type, data))

    items = validate_files(raw, settings)
    job = container.jobs.create(total=len(items))

    async def _work(job: IngestionJob) -> None:
        for item in items:
            try:
                result = await container.pipeline.ingest(item, progress=job.touch)
            except AppError as exc:
                job.record_error(
                    {"filename": item.filename, "code": exc.code, "message": exc.message},
                    exc,
                )
                logger.warning(
                    "upload.file_failed",
                    extra={"file": item.filename, "code": exc.code},
                )
            else:
                job.record_document(_document_out(result.document).model_dump(mode="json"))
            await container.jobs.events.publish({"type": "job.progress", **job.to_dict()})

    if background:
        container.jobs.submit(job, _work)
        return UploadResponse(
            success=True, documents_processed=0, documents=[], job_id=job.id
        )

    await container.jobs.run_inline(job, _work)

    if job.processed == 0 and job.failures:
        # Nothing succeeded: surface the real typed error (parse/validation).
        first = job.failures[0]
        if isinstance(first, AppError):
            raise first
        raise IngestionError(str(first))

    return UploadResponse(
        success=job.failed == 0,
        documents_processed=job.processed,
        documents=[DocumentOut.model_validate(doc) for doc in job.documents],
        job_id=job.id,
    )


@router.get("/documents", response_model=DocumentListResponse, summary="List documents")
async def list_documents(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> DocumentListResponse:
    container = get_container(request)
    documents = await container.documents.list(limit=limit, offset=offset)
    return DocumentListResponse(documents=[_document_out(d) for d in documents])


@router.get(
    "/documents/{document_id}",
    response_model=DocumentDetailResponse,
    summary="Document detail",
)
async def get_document(request: Request, document_id: UUID) -> DocumentDetailResponse:
    container = get_container(request)
    document = await container.documents.get_by_id(document_id)
    if document is None:
        raise NotFoundError(f"Document {document_id} not found")
    return DocumentDetailResponse(document=_document_out(document))


@router.get(
    "/documents/{document_id}/chunks",
    response_model=ChunkListResponse,
    summary="Stored chunks of a document (source preview / citation highlighting)",
)
async def list_chunks(request: Request, document_id: UUID) -> ChunkListResponse:
    container = get_container(request)
    document = await container.documents.get_by_id(document_id)
    if document is None:
        raise NotFoundError(f"Document {document_id} not found")
    chunks = await container.documents.list_chunks(document_id)
    return ChunkListResponse(
        chunks=[
            ChunkOut(
                chunk_id=chunk.id,
                page_number=chunk.page_number,
                start_page=chunk.start_page,
                end_page=chunk.end_page,
                chunk_index=chunk.chunk_index,
                text=chunk.text,
                token_count=chunk.token_count,
            )
            for chunk in chunks
        ]
    )


@router.delete(
    "/documents/{document_id}",
    response_model=DeleteDocumentResponse,
    summary="Delete a document (vector points + rows)",
)
async def delete_document(request: Request, document_id: UUID) -> DeleteDocumentResponse:
    container = get_container(request)
    document = await container.documents.get_by_id(document_id)
    if document is None:
        raise NotFoundError(f"Document {document_id} not found")

    # Vectors first: if this fails we abort with nothing deleted (consistent
    # state). If the row delete then fails, a retry is safe - vector deletion
    # is idempotent.
    deleted_vectors = await container.vector_store.delete_document(document_id)
    await container.documents.delete(document_id)
    return DeleteDocumentResponse(success=True, deleted_vectors=deleted_vectors)
