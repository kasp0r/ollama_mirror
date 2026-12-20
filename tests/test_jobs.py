from __future__ import annotations

import asyncio

import pytest

from ollama_mirror.jobs import JobManager
from ollama_mirror.models import JobStatus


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
