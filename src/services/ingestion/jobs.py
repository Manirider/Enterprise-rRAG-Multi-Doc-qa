"""Background ingestion jobs + a tiny pub/sub event bus for WebSocket updates.

Design
------
* **In-process job registry** - jobs are short-lived (seconds to minutes) and
  bound to the API process that accepted the upload, so a database-backed
  queue would add operational surface without benefit. The interface
  (``create/get/submit``) keeps the door open for Redis/RQ later.
* **Bounded concurrency** - ``INGESTION_WORKERS`` gates how many uploads
  process at once, protecting embedding rate limits and event-loop latency.
* **EventBus** - decouples job progress from WebSocket connections: jobs
  publish, sockets subscribe. Slow consumers drop their *oldest* event instead
  of blocking ingestion (progress is idempotent, latest state always wins).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from core.config import Settings
from core.logging import get_logger

logger = get_logger(__name__)


@dataclass(slots=True)
class IngestionJob:
    """Mutable job state (also the API response DTO via ``to_dict``)."""

    id: str
    total: int
    status: str = "pending"  # pending | running | completed | failed
    stage: str = "queued"
    processed: int = 0
    documents: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # Live exception objects (in-memory only) so the synchronous upload path
    # can re-raise the original typed error instead of a lossy string.
    failures: list[BaseException] = field(default_factory=list, repr=False)

    @staticmethod
    def create(total: int) -> IngestionJob:
        return IngestionJob(id=uuid.uuid4().hex, total=total)

    def touch(self, stage: str | None = None) -> None:
        if stage:
            self.stage = stage
        self.updated_at = time.time()

    def record_document(self, payload: dict[str, Any]) -> None:
        self.processed += 1
        self.documents.append(payload)
        self.touch()

    def record_error(
        self, payload: dict[str, Any], exc: BaseException | None = None
    ) -> None:
        self.errors.append(payload)
        if exc is not None:
            self.failures.append(exc)
        self.touch()

    @property
    def failed(self) -> int:
        return len(self.errors)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.id,
            "status": self.status,
            "stage": self.stage,
            "processed": self.processed,
            "failed": self.failed,
            "total": self.total,
            "documents": self.documents,
            "errors": self.errors,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class EventBus:
    """Fan-out of job events to any number of subscribers (WebSocket rooms)."""

    def __init__(self, max_pending: int = 256) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._max_pending = max_pending

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_pending)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    async def publish(self, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()  # drop oldest: progress is replaceable
                    queue.put_nowait(event)
                except (asyncio.QueueEmpty, asyncio.QueueFull):  # pragma: no cover
                    self._subscribers.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)


class JobManager:
    """Lifecycle + concurrency control for background ingestion."""

    def __init__(self, settings: Settings, events: EventBus | None = None) -> None:
        self._settings = settings
        self._events = events or EventBus()
        self._jobs: dict[str, IngestionJob] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._semaphore = asyncio.Semaphore(max(1, settings.INGESTION_WORKERS))

    @property
    def events(self) -> EventBus:
        return self._events

    # --- lifecycle ---------------------------------------------------------
    def create(self, total: int) -> IngestionJob:
        self.purge_expired()
        job = IngestionJob.create(total)
        self._jobs[job.id] = job
        logger.info("job.created", extra={"job_id": job.id, "total": total})
        return job

    def get(self, job_id: str) -> IngestionJob | None:
        return self._jobs.get(job_id)

    def snapshot(self) -> list[IngestionJob]:
        """All known jobs (admin dashboards / stats)."""
        return list(self._jobs.values())

    def submit(
        self,
        job: IngestionJob,
        work: Callable[[IngestionJob], Awaitable[None]],
    ) -> asyncio.Task[None]:
        """Run ``work`` in the background under the concurrency semaphore."""
        task = asyncio.create_task(self._guarded_run(job, work))
        self._tasks[job.id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job.id, None))
        return task

    async def run_inline(
        self,
        job: IngestionJob,
        work: Callable[[IngestionJob], Awaitable[None]],
    ) -> None:
        """Run ``work`` now (synchronous upload mode) but with job reporting."""
        await self._guarded_run(job, work)

    async def wait(self, job_id: str) -> IngestionJob | None:
        """Await a background job (used by tests and the sync upload path)."""
        task = self._tasks.get(job_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        return self._jobs.get(job_id)

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # --- internals ---------------------------------------------------------
    async def _guarded_run(
        self,
        job: IngestionJob,
        work: Callable[[IngestionJob], Awaitable[None]],
    ) -> None:
        async with self._semaphore:
            job.status = "running"
            job.touch("starting")
            await self._publish("job.progress", job)
            try:
                await work(job)
            except asyncio.CancelledError:
                job.status = "failed"
                job.error = "cancelled"
                job.touch()
                await self._publish("job.failed", job)
                raise
            except Exception as exc:
                job.status = "failed"
                job.error = str(exc)[:500]
                job.record_error(
                    {"filename": "-", "code": getattr(exc, "code", "JOB_FAILED"),
                     "message": job.error},
                    exc,
                )
                job.touch("failed")
                logger.error(
                    "job.failed", extra={"job_id": job.id, "error": job.error}, exc_info=True
                )
                await self._publish("job.failed", job)
            else:
                # "completed" = the runner finished; per-file failures (if any)
                # are visible in job.errors/failed so clients can report
                # partial success without inventing a new status value.
                job.status = "completed"
                job.touch("done")
                logger.info(
                    "job.completed",
                    extra={
                        "job_id": job.id,
                        "processed": job.processed,
                        "failed": job.failed,
                        "total": job.total,
                    },
                )
                await self._publish("job.completed", job)

    async def _publish(self, event_type: str, job: IngestionJob) -> None:
        await self._events.publish({"type": event_type, **job.to_dict()})

    def purge_expired(self) -> int:
        """Drop finished jobs past the retention window (memory hygiene)."""
        cutoff = time.time() - self._settings.JOB_RETENTION_MINUTES * 60
        expired = [
            job_id
            for job_id, job in self._jobs.items()
            if job.status in {"completed", "failed"} and job.updated_at < cutoff
        ]
        for job_id in expired:
            self._jobs.pop(job_id, None)
        return len(expired)
