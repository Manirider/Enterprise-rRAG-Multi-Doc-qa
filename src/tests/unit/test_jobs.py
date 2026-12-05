"""Background job manager + event bus unit tests."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from core.config import Settings
from services.ingestion.jobs import EventBus, IngestionJob, JobManager

pytestmark = pytest.mark.unit


def _settings(**overrides: Any) -> Settings:
    payload = {
        "ENVIRONMENT": "test",
        "OPENAI_API_KEY": "test-key",
        "QDRANT_URL": "http://qdrant.invalid:6333",
        "JOB_RETENTION_MINUTES": 60,
        "INGESTION_WORKERS": 2,
    }
    payload.update(overrides)
    return Settings(**payload)


class TestIngestionJob:
    def test_create_generates_id_and_defaults(self) -> None:
        job = IngestionJob.create(total=3)
        assert job.id and len(job.id) == 32  # uuid4().hex
        assert job.total == 3
        assert job.status == "pending"
        assert job.stage == "queued"
        assert job.processed == 0

    def test_record_document_and_error(self) -> None:
        job = IngestionJob.create(total=2)
        job.record_document({"filename": "a.pdf"})
        job.record_error({"filename": "b.pdf", "code": "PARSE_FAILED"}, ValueError("x"))
        assert job.processed == 1
        assert job.failed == 1
        assert job.failures and isinstance(job.failures[0], ValueError)

    def test_to_dict_is_json_friendly(self) -> None:
        job = IngestionJob.create(total=1)
        payload = job.to_dict()
        assert payload["job_id"] == job.id
        assert payload["total"] == 1
        assert payload["errors"] == []
        assert "failures" not in payload  # live exceptions never serialized

    def test_touch_updates_stage_and_timestamp(self) -> None:
        job = IngestionJob.create(total=1)
        before = job.updated_at
        job.touch("embedding")
        assert job.stage == "embedding"
        assert job.updated_at >= before


class TestEventBus:
    async def test_publish_reaches_subscriber(self) -> None:
        bus = EventBus()
        queue = bus.subscribe()
        assert bus.subscriber_count == 1
        await bus.publish({"type": "job.progress", "job_id": "x"})
        event = queue.get_nowait()
        assert event["type"] == "job.progress"

    async def test_unsubscribe_stops_delivery(self) -> None:
        bus = EventBus()
        queue = bus.subscribe()
        bus.unsubscribe(queue)
        assert bus.subscriber_count == 0
        await bus.publish({"type": "ignored"})
        assert queue.empty()

    async def test_slow_consumer_drops_oldest(self) -> None:
        bus = EventBus(max_pending=2)
        queue = bus.subscribe()
        for i in range(4):
            await bus.publish({"seq": i})
        # Queue holds the two most recent events (progress is replaceable).
        first = queue.get_nowait()
        second = queue.get_nowait()
        assert [first["seq"], second["seq"]] == [2, 3]

    async def test_multiple_subscribers_all_receive(self) -> None:
        bus = EventBus()
        q1, q2 = bus.subscribe(), bus.subscribe()
        await bus.publish({"type": "job.completed"})
        assert not q1.empty() and not q2.empty()


class TestJobManager:
    async def test_submit_runs_work_and_completes(self) -> None:
        manager = JobManager(_settings())
        job = manager.create(total=1)

        async def work(job: IngestionJob) -> None:
            job.record_document({"filename": "a.pdf"})

        manager.submit(job, work)
        finished = await manager.wait(job.id)
        assert finished is not None
        assert finished.status == "completed"
        assert finished.stage == "done"
        assert finished.processed == 1

    async def test_work_failure_marks_job_failed(self) -> None:
        manager = JobManager(_settings())
        job = manager.create(total=1)

        async def work(job: IngestionJob) -> None:
            raise RuntimeError("embedding exploded")

        manager.submit(job, work)
        finished = await manager.wait(job.id)
        assert finished is not None
        assert finished.status == "failed"
        assert "embedding exploded" in (finished.error or "")
        assert finished.failed == 1
        assert finished.errors[0]["code"] == "JOB_FAILED"

    async def test_run_inline_executes_immediately(self) -> None:
        manager = JobManager(_settings())
        job = manager.create(total=1)

        async def work(job: IngestionJob) -> None:
            job.touch("parsing")

        await manager.run_inline(job, work)
        assert job.status == "completed"
        assert job.stage == "done"

    async def test_partial_failures_keep_completed_status(self) -> None:
        manager = JobManager(_settings())
        job = manager.create(total=2)

        async def work(job: IngestionJob) -> None:
            job.record_document({"filename": "good.pdf"})
            job.record_error({"filename": "bad.pdf", "code": "PARSE_FAILED"})

        await manager.run_inline(job, work)
        assert job.status == "completed"  # runner finished
        assert job.processed == 1
        assert job.failed == 1

    async def test_concurrency_is_bounded(self) -> None:
        manager = JobManager(_settings(INGESTION_WORKERS=1))
        running = 0
        peak = 0

        async def work(job: IngestionJob) -> None:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.02)
            running -= 1

        jobs = [manager.create(total=1) for _ in range(3)]
        for job in jobs:
            manager.submit(job, work)
        await asyncio.gather(*(manager.wait(j.id) for j in jobs))
        assert peak == 1  # single worker serialized the jobs

    async def test_get_and_snapshot(self) -> None:
        manager = JobManager(_settings())
        job = manager.create(total=1)
        assert manager.get(job.id) is job
        assert manager.get("missing") is None
        assert manager.snapshot() == [job]

    async def test_purge_expired_drops_old_finished_jobs(self) -> None:
        manager = JobManager(_settings(JOB_RETENTION_MINUTES=60))
        job = manager.create(total=1)
        job.status = "completed"
        # Age the job past the retention window.
        job.updated_at -= 120 * 60
        assert manager.purge_expired() == 1
        assert manager.get(job.id) is None

    async def test_purge_keeps_running_and_recent_jobs(self) -> None:
        manager = JobManager(_settings(JOB_RETENTION_MINUTES=60))
        running = manager.create(total=1)
        running.status = "running"
        running.updated_at -= 120 * 60
        recent = manager.create(total=1)
        recent.status = "completed"
        assert manager.purge_expired() == 0
        assert manager.get(running.id) is running
        assert manager.get(recent.id) is recent

    async def test_shutdown_cancels_running_tasks(self) -> None:
        manager = JobManager(_settings())
        job = manager.create(total=1)

        async def work(job: IngestionJob) -> None:
            await asyncio.sleep(30)

        manager.submit(job, work)
        # Wait until the worker actually picked the job up, then cancel it.
        for _ in range(200):
            if job.status == "running":
                break
            await asyncio.sleep(0.005)
        assert job.status == "running"
        await manager.shutdown()
        finished = manager.get(job.id)
        assert finished is not None
        assert finished.status == "failed"
        assert finished.error == "cancelled"

    async def test_events_flow_from_jobs_to_bus(self) -> None:
        manager = JobManager(_settings())
        queue = manager.events.subscribe()
        job = manager.create(total=1)

        async def work(job: IngestionJob) -> None:
            job.record_document({"filename": "a.pdf"})

        manager.submit(job, work)
        await manager.wait(job.id)

        types: list[str] = []
        while not queue.empty():
            types.append(queue.get_nowait()["type"])
        assert types[0] == "job.progress"
        assert types[-1] == "job.completed"
