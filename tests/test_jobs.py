from __future__ import annotations

import asyncio

import pytest

from ollama_mirror.jobs import JobManager
from ollama_mirror.models import JobStatus, ProgressEvent


@pytest.mark.asyncio
async def test_job_lifecycle_and_subscription() -> None:
    manager = JobManager()

    async def runner(context) -> dict[str, str]:
        context.progress_callback(
            __import__("ollama_mirror.models", fromlist=["ProgressEvent"]).ProgressEvent(
                kind="status", message="halfway", completed=1, total=2
            )
        )
        await asyncio.sleep(0)
        return {"ok": "yes"}

    job = await manager.submit("test", ["model"], runner)
    events = []
    async for event in manager.subscribe(job.id):
        events.append(event)
    finished = manager.get(job.id)
    assert finished is not None
    assert finished.status == JobStatus.succeeded
    assert finished.result == {"ok": "yes"}
    assert events[-1].status == JobStatus.succeeded
    assert any(event.message == "halfway" for event in events)
    await manager.shutdown()


@pytest.mark.asyncio
async def test_subscribe_finished_job_yields_single_event() -> None:
    manager = JobManager()

    async def runner(context) -> dict[str, str]:
        return {"ok": "yes"}

    job = await manager.submit("test", [], runner)
    for _ in range(20):
        current = manager.get(job.id)
        if current and current.status in {JobStatus.succeeded, JobStatus.failed}:
            break
        await asyncio.sleep(0)
    events = [event async for event in manager.subscribe(job.id)]
    assert len(events) == 1
    assert events[0].status == JobStatus.succeeded
    await manager.shutdown()


@pytest.mark.asyncio
async def test_job_aggregates_bandwidth_and_eta() -> None:
    manager = JobManager()

    async def runner(context) -> None:
        context.progress_callback(
            ProgressEvent(kind="download", digest="sha256:" + "a" * 64, completed=50, total=100)
        )
        await asyncio.sleep(0.01)
        context.progress_callback(
            ProgressEvent(kind="download", digest="sha256:" + "b" * 64, completed=25, total=50)
        )
        current = manager.get(context.job_id)
        assert current is not None
        assert current.completed_bytes == 75
        assert current.total_bytes == 150
        assert current.progress == 0.5
        assert current.bytes_per_second is not None
        assert current.eta_seconds is not None and current.eta_seconds > 0
        await asyncio.sleep(0.01)
        context.progress_callback(
            ProgressEvent(kind="download", digest="sha256:" + "a" * 64, completed=100, total=100)
        )
        context.progress_callback(
            ProgressEvent(kind="download", digest="sha256:" + "b" * 64, completed=50, total=50)
        )

    job = await manager.submit("test", [], runner)
    for _ in range(100):
        current = manager.get(job.id)
        if current and current.status in {JobStatus.succeeded, JobStatus.failed}:
            break
        await asyncio.sleep(0.005)
    finished = manager.get(job.id)
    assert finished is not None
    assert finished.completed_bytes == 150
    assert finished.total_bytes == 150
    assert finished.progress == 1.0
    assert finished.eta_seconds == 0
    await manager.shutdown()
