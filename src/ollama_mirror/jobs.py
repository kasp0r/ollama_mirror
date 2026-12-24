"""In-process background job manager used by the HTTP API.

Jobs are intentionally in-memory: mirror operations are idempotent and can be
restarted safely.  A persistent job history can be added later without
changing the API contract.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from .models import Job, JobEvent, JobStatus, ProgressEvent, utcnow
from .progress import ProgressCallback

JobRunner = Callable[["JobContext"], Awaitable[dict[str, Any] | None]]
BYTE_PROGRESS_KINDS = {"download", "upload", "pull", "create", "backup", "restore", "copy"}


class JobContext:
    def __init__(self, manager: JobManager, job_id: str) -> None:
        self._manager = manager
        self.job_id = job_id

    @property
    def progress_callback(self) -> ProgressCallback:
        return self._manager._progress_callback(self.job_id)


class JobManager:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._subscribers: dict[str, list[asyncio.Queue[JobEvent]]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._last_publish: dict[str, float] = {}
        self._progress_tasks: dict[str, dict[str, list[int]]] = {}
        # job id -> [last monotonic time, last completed bytes, smoothed rate]
        self._rate_measurements: dict[str, list[float]] = {}

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def list_jobs(self) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda job: job.created_at, reverse=True)

    async def submit(self, kind: str, models: list[str], runner: JobRunner) -> Job:
        job = Job(id=uuid.uuid4().hex, kind=kind, models=models, message="queued")
        self._jobs[job.id] = job
        self._subscribers[job.id] = []
        self._progress_tasks[job.id] = {}
        task = asyncio.create_task(self._run(job, runner), name=f"job-{job.id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    async def _run(self, job: Job, runner: JobRunner) -> None:
        job.status = JobStatus.running
        job.message = "running"
        job.updated_at = utcnow()
        self._publish(job, force=True)
        context = JobContext(self, job.id)
        try:
            result = await runner(context)
            job.status = JobStatus.succeeded
            job.progress = 1.0
            if job.total_bytes:
                job.completed_bytes = job.total_bytes
            job.eta_seconds = 0.0
            job.message = "completed"
            job.result = result
        except asyncio.CancelledError:
            job.status = JobStatus.cancelled
            job.message = "cancelled"
            raise
        except Exception as exc:
            job.status = JobStatus.failed
            job.error = str(exc)
            job.message = "failed"
        finally:
            job.updated_at = utcnow()
            self._progress_tasks.pop(job.id, None)
            self._rate_measurements.pop(job.id, None)
            self._publish(job, force=True)

    def _progress_callback(self, job_id: str) -> ProgressCallback:
        def callback(event: ProgressEvent) -> None:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if event.total > 0 and event.kind in BYTE_PROGRESS_KINDS:
                tasks = self._progress_tasks.setdefault(job_id, {})
                key = ":".join(
                    part
                    for part in (
                        event.target,
                        event.kind,
                        event.digest or event.model,
                    )
                    if part
                )
                task = tasks.setdefault(key, [0, 0])
                task[0] = min(event.completed, event.total)
                task[1] = event.total
                completed = sum(item[0] for item in tasks.values())
                total = sum(item[1] for item in tasks.values())
                job.completed_bytes = completed
                job.total_bytes = total
                job.progress = min(1.0, completed / total) if total else 0.0

                now = time.monotonic()
                measurement = self._rate_measurements.get(job_id)
                if measurement is None:
                    self._rate_measurements[job_id] = [now, float(completed), 0.0]
                else:
                    elapsed = now - measurement[0]
                    if elapsed > 0:
                        delta = max(0.0, completed - measurement[1])
                        if delta:
                            instantaneous = delta / elapsed
                            previous_rate = measurement[2]
                            rate = (
                                instantaneous
                                if previous_rate <= 0
                                else 0.75 * previous_rate + 0.25 * instantaneous
                            )
                            measurement[2] = rate
                        measurement[0] = now
                        measurement[1] = float(completed)
                rate = self._rate_measurements[job_id][2]
                job.bytes_per_second = rate if rate > 0 else None
                remaining = max(0, total - completed)
                job.eta_seconds = remaining / rate if remaining and rate > 0 else None
            if event.message:
                job.message = event.message
            job.updated_at = utcnow()
            self._publish(job, force=event.kind == "status")

        return callback

    @staticmethod
    def _event_for(job: Job) -> JobEvent:
        return JobEvent(
            job_id=job.id,
            status=job.status,
            progress=job.progress,
            completed_bytes=job.completed_bytes,
            total_bytes=job.total_bytes,
            bytes_per_second=job.bytes_per_second,
            eta_seconds=job.eta_seconds,
            message=job.message,
            data={"error": job.error} if job.error else {},
        )

    def _publish(self, job: Job, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_publish.get(job.id, 0.0) < 0.1:
            return
        self._last_publish[job.id] = now
        event = self._event_for(job)
        for queue in list(self._subscribers.get(job.id, [])):
            queue.put_nowait(event)

    async def subscribe(self, job_id: str) -> AsyncIterator[JobEvent]:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        queue: asyncio.Queue[JobEvent] = asyncio.Queue()
        self._subscribers.setdefault(job_id, []).append(queue)
        try:
            snapshot = self._event_for(job)
            yield snapshot
            if snapshot.status in {JobStatus.succeeded, JobStatus.failed, JobStatus.cancelled}:
                return
            while True:
                event = await queue.get()
                yield event
                if event.status in {JobStatus.succeeded, JobStatus.failed, JobStatus.cancelled}:
                    return
        finally:
            subscribers = self._subscribers.get(job_id, [])
            if queue in subscribers:
                subscribers.remove(queue)

    async def shutdown(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
