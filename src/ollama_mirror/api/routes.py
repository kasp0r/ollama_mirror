"""HTTP routes.  All handlers delegate to :class:`MirrorService`."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect

from ..config import config_file_path
from ..config_service import env_overrides
from ..jobs import JobManager
from ..models import Job, ModelQuery, OllamaDeploymentStatus, is_cloud_tag_name
from ..service import MirrorService, parse_refs
from .schemas import (
    ModelOperationRequest,
    OllamaOperationRequest,
    RemoveResponse,
    VerifyRequest,
)


async def _check_api_auth(connection: Request | WebSocket) -> None:
    settings = connection.app.state.settings
    if not settings.api_auth_required:
        return
    authorization = connection.headers.get("authorization", "")
    scheme, separator, key = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not key or len(key) > 256:
        raise HTTPException(
            status_code=401,
            detail="API Bearer admin key required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    state = connection.app.state.webui
    ip = connection.client.host if connection.client else ""
    if await asyncio.to_thread(state.login_blocked, "admin", ip):
        raise HTTPException(status_code=429, detail="Too many failed authentication attempts")
    valid = await asyncio.to_thread(state.authenticate_api_key, "admin", key)
    if not valid:
        await asyncio.to_thread(
            state.audit,
            username="admin",
            action="auth.login",
            detail=(f"API Bearer rejected: {getattr(connection, 'method', 'WS')} {connection.url.path}"),
            success=False,
            ip=ip,
            user_agent=connection.headers.get("user-agent", ""),
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid API Bearer admin key",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def require_api_auth(request: Request) -> None:
    """Require the generated admin key as an HTTP Bearer credential."""
    await _check_api_auth(request)


async def require_ws_auth(websocket: WebSocket) -> None:
    await _check_api_auth(websocket)


router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_api_auth)])
ws_router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_ws_auth)])


def get_service(request: Request) -> MirrorService:
    return request.app.state.service


def get_jobs(request: Request) -> JobManager:
    return request.app.state.jobs


@router.get("/status")
async def status(service: MirrorService = Depends(get_service)) -> dict[str, Any]:
    return await service.status()


@router.get("/config")
async def config(service: MirrorService = Depends(get_service)) -> dict[str, Any]:
    settings = service.settings
    path = config_file_path()
    return {
        "mirror_dir": str(settings.mirror_dir),
        "ollama_host": settings.ollama_host,
        "ollama_deployments": settings.ollama_deployments,
        "registry_url": settings.registry_url,
        "catalog_base_url": settings.catalog_base_url,
        "config_file": str(path),
        "config_file_exists": path.exists(),
        "env_overrides": env_overrides(),
    }


# ------------------------------------------------------------------ catalog
@router.get("/catalog/models")
async def catalog_models(
    text: str | None = None,
    capability: list[str] = Query(default=[]),
    min_size_gb: float | None = Query(default=None, ge=0),
    max_size_gb: float | None = Query(default=None, ge=0),
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    only_mirrored: bool = False,
    only_local: bool = False,
    include_cloud: bool | None = None,
    sort_by: str = "name",
    descending: bool = False,
    limit: int | None = Query(default=None, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    refresh: bool = False,
    sort: str = "popular",
    service: MirrorService = Depends(get_service),
) -> list[dict[str, Any]]:
    if sort_by not in {"name", "updated", "size", "pulls"}:
        raise HTTPException(status_code=400, detail="Invalid sort_by")
    query = ModelQuery(
        text=text,
        capabilities=capability,
        min_size_bytes=int(min_size_gb * 1_000_000_000) if min_size_gb is not None else None,
        max_size_bytes=int(max_size_gb * 1_000_000_000) if max_size_gb is not None else None,
        updated_after=updated_after,
        updated_before=updated_before,
        only_mirrored=only_mirrored,
        only_local=only_local,
        include_cloud=service.settings.include_cloud if include_cloud is None else include_cloud,
        sort_by=sort_by,
        descending=descending,
        limit=limit,
        offset=offset,
    )
    models = await service.catalog_models(query, refresh=refresh, sort=sort)
    return [model.model_dump(mode="json") for model in models]


@router.get("/catalog/models/{name}/tags")
async def catalog_tags(
    name: str,
    refresh: bool = False,
    include_cloud: bool | None = None,
    service: MirrorService = Depends(get_service),
) -> list[dict[str, Any]]:
    tags = await service.catalog_tags(name, refresh=refresh)
    if not (service.settings.include_cloud if include_cloud is None else include_cloud):
        tags = [tag for tag in tags if not is_cloud_tag_name(tag.tag)]
    return [tag.model_dump(mode="json") for tag in tags]


# -------------------------------------------------------------------- mirror
@router.get("/mirror/models")
async def mirror_models(service: MirrorService = Depends(get_service)) -> list[dict[str, Any]]:
    models = await service.mirror_models()
    return [model.model_dump(mode="json") for model in models]


@router.get("/mirror/stats")
async def mirror_stats(service: MirrorService = Depends(get_service)) -> dict[str, Any]:
    stats = await service.mirror_stats()
    return stats.model_dump(mode="json")


@router.post("/mirror/pull", response_model=Job)
async def mirror_pull(
    body: ModelOperationRequest,
    service: MirrorService = Depends(get_service),
    jobs: JobManager = Depends(get_jobs),
) -> Job:
    refs = parse_refs(body.models, service.settings)

    async def runner(context: Any) -> dict[str, Any]:
        result = await service.pull_to_mirror(refs, progress=context.progress_callback, force=body.force)
        return {"models": [item.display_name for item in result]}

    return await jobs.submit("mirror.pull", [ref.display_name for ref in refs], runner)


@router.post("/mirror/import", response_model=Job)
async def mirror_import(
    body: OllamaOperationRequest,
    service: MirrorService = Depends(get_service),
    jobs: JobManager = Depends(get_jobs),
) -> Job:
    refs = parse_refs(body.models, service.settings)
    targets = service.resolve_ollama_targets(body.targets)

    async def runner(context: Any) -> dict[str, Any]:
        result = await service.import_to_ollama(
            refs,
            progress=context.progress_callback,
            force=body.force,
            targets=targets,
        )
        return {"models": [item.model_dump(mode="json") for item in result]}

    return await jobs.submit("mirror.import", [ref.display_name for ref in refs], runner)


@router.post("/mirror/verify", response_model=Job)
async def mirror_verify(
    body: VerifyRequest,
    service: MirrorService = Depends(get_service),
    jobs: JobManager = Depends(get_jobs),
) -> Job:
    refs = parse_refs(body.models, service.settings) if body.models else None

    async def runner(context: Any) -> dict[str, Any]:
        result = await service.verify_mirror(refs, full=body.full, progress=context.progress_callback)
        return {"results": [item.model_dump(mode="json") for item in result]}

    return await jobs.submit("mirror.verify", body.models, runner)


@router.delete("/mirror/models/{name}", response_model=RemoveResponse)
async def mirror_remove(
    name: str,
    tag: str | None = None,
    gc: bool = True,
    service: MirrorService = Depends(get_service),
) -> RemoveResponse:
    ref = parse_refs([name], service.settings)[0]
    if tag:
        ref = replace(ref, tag=tag)
    removed = await service.remove_from_mirror([ref], gc=gc)
    if not removed:
        raise HTTPException(status_code=404, detail=f"{ref.display_name} is not in the mirror")
    return RemoveResponse(removed=removed)


# -------------------------------------------------------------------- daemon
@router.get("/ollama/deployments")
async def ollama_deployments(
    check: bool = True,
    service: MirrorService = Depends(get_service),
) -> list[dict[str, Any]]:
    if check:
        statuses = await service.deployment_statuses()
        return [item.model_dump(mode="json") for item in statuses]
    return [
        OllamaDeploymentStatus(**item.model_dump()).model_dump(mode="json")
        for item in service.ollama_deployments()
    ]


@router.get("/daemon/models")
async def daemon_models(
    target: str | None = None,
    service: MirrorService = Depends(get_service),
) -> list[dict[str, Any]]:
    models = await service.daemon_models(target=target)
    return [model.model_dump(mode="json") for model in models]


@router.post("/daemon/pull", response_model=Job)
async def daemon_pull(
    body: OllamaOperationRequest,
    service: MirrorService = Depends(get_service),
    jobs: JobManager = Depends(get_jobs),
) -> Job:
    targets = service.resolve_ollama_targets(body.targets)

    async def runner(context: Any) -> dict[str, Any]:
        result = await service.daemon_pull(body.models, progress=context.progress_callback, targets=targets)
        return {"models": [item.model_dump(mode="json") for item in result]}

    return await jobs.submit("daemon.pull", body.models, runner)


# ----------------------------------------------------------------------- jobs
@router.get("/jobs", response_model=list[Job])
async def list_jobs(jobs: JobManager = Depends(get_jobs)) -> list[Job]:
    return jobs.list_jobs()


@router.get("/jobs/{job_id}", response_model=Job)
async def get_job(job_id: str, jobs: JobManager = Depends(get_jobs)) -> Job:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@ws_router.websocket("/jobs/{job_id}/events")
async def job_events(websocket: WebSocket, job_id: str) -> None:
    jobs: JobManager = websocket.app.state.jobs
    if jobs.get(job_id) is None:
        await websocket.close(code=1008, reason="Job not found")
        return
    await websocket.accept()
    try:
        async for event in jobs.subscribe(job_id):
            await websocket.send_json(event.model_dump(mode="json"))
    except KeyError:
        await websocket.close(code=1008, reason="Job not found")
    except WebSocketDisconnect:
        pass
