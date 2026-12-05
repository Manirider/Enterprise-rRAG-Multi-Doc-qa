"""WebSocket endpoint pushing real-time ingestion job progress.

Protocol (JSON text frames, server -> client)::

    {"type": "job.progress",    "job_id": "...", "processed": 2, "total": 5, ...}
    {"type": "job.completed",   "job_id": "...", ...}
    {"type": "job.failed",      "job_id": "...", "error": "...", ...}
    {"type": "ping"}            # keep-alive

The client may send any text (e.g. ``pong``) - messages are ignored except for
disconnect detection. Two concurrent loops (sender/receiver) guarantee the
server notices a dropped socket even while no job events are flowing.
"""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from api.dependencies.access import get_container
from core.logging import get_logger
from core.security import constant_time_equals

logger = get_logger(__name__)

router = APIRouter()


@router.websocket("/ws/jobs")
async def jobs_socket(
    websocket: WebSocket,
    api_key: str | None = Query(default=None, description="API key for WS clients"),
) -> None:
    container = get_container(websocket)

    # Browser WebSocket APIs cannot set headers, so the key may arrive as a
    # query parameter - validated with the same constant-time comparison.
    settings = container.settings
    if settings.auth_required and (
        not api_key or not constant_time_equals(api_key, settings.API_KEY or "")
    ):
        await websocket.close(code=4401, reason="Missing or invalid API key")
        return

    await websocket.accept()
    queue = container.jobs.events.subscribe()
    logger.info("ws.connected", extra={"subscribers": container.jobs.events.subscriber_count})

    async def _sender() -> None:
        while True:
            event = await queue.get()
            await websocket.send_json(event)

    async def _receiver() -> None:
        while True:
            await websocket.receive_text()  # raises on disconnect

    sender = asyncio.create_task(_sender())
    receiver = asyncio.create_task(_receiver())
    try:
        done, _pending = await asyncio.wait(
            {sender, receiver}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, WebSocketDisconnect):
                logger.warning("ws.task_error", extra={"error": str(exc)})
    finally:
        for task in (sender, receiver):
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(sender, receiver, return_exceptions=True)
        container.jobs.events.unsubscribe(queue)
        logger.info(
            "ws.disconnected",
            extra={"subscribers": container.jobs.events.subscriber_count},
        )
        with contextlib.suppress(RuntimeError):
            await websocket.close()
