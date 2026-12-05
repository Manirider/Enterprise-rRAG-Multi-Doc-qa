"""Chat endpoints: non-streaming JSON and SSE streaming."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from api.dependencies import get_container, require_api_key
from api.schemas.chat import ChatRequest, ChatResponse
from core.exceptions import AppError
from core.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(
    prefix="/api",
    tags=["chat"],
    dependencies=[Depends(require_api_key)],
)


@router.post(
    "/chat",
    response_model=ChatResponse,
    summary="Ask a question (grounded answer + citations)",
)
async def chat(request: Request, payload: ChatRequest) -> ChatResponse:
    container = get_container(request)
    result = await container.query_service.ask(
        payload.query, session_id=payload.session_id, top_k=payload.top_k
    )
    return ChatResponse.model_validate(result.to_dict())


@router.post(
    "/chat/stream",
    summary="Ask a question with Server-Sent Events streaming",
    responses={
        200: {
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "example": (
                        'event: meta\n'
                        'data: {"session_id": "...", "context_found": true}\n\n'
                        'event: delta\n'
                        'data: {"text": "Total revenue"}\n\n'
                        'event: citations\n'
                        'data: {"citations": []}\n\n'
                        'event: done\n'
                        'data: {"session_id": "...", "usage": {...}}\n\n'
                    ),
                }
            }
        }
    },
)
async def chat_stream(request: Request, payload: ChatRequest) -> StreamingResponse:
    """Stream the answer as SSE.

    Events: ``meta`` -> ``delta``* -> ``citations`` -> ``done`` (or ``error``).

    Errors *before* the first event (validation, unknown session) propagate as
    normal HTTP status codes; errors *during* generation are emitted as an
    ``error`` event because the 200 stream is already open.
    """
    container = get_container(request)
    generator = container.query_service.ask_stream(
        payload.query, session_id=payload.session_id, top_k=payload.top_k
    )

    # Prime the generator: it raises typed errors (404/422) while we can still
    # answer with a proper HTTP status instead of a broken stream.
    first_event = await generator.__anext__()

    async def _sse() -> AsyncIterator[bytes]:
        yield _encode(first_event)
        try:
            async for event in generator:
                yield _encode(event)
        except AppError as exc:
            logger.warning("chat.stream_error", extra={"code": exc.code})
            yield _encode({"event": "error", "data": {"message": exc.message, "code": exc.code}})
        except Exception:
            logger.error("chat.stream_crashed", exc_info=True)
            yield _encode(
                {
                    "event": "error",
                    "data": {"message": "Generation failed", "code": "INTERNAL_ERROR"},
                }
            )

    return StreamingResponse(
        _sse(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # disable proxy buffering (nginx)
        },
    )


def _encode(event: dict[str, Any]) -> bytes:
    """Serialize one SSE frame (``event:`` + ``data:`` + blank line)."""
    name = event.get("event", "message")
    data = json.dumps(event.get("data", {}), ensure_ascii=False, default=str)
    return f"event: {name}\ndata: {data}\n\n".encode()
