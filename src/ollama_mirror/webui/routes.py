"""Authenticated HTTP routes for the WebUI."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from ..api.schemas import ModelOperationRequest, OllamaOperationRequest
from ..config import Settings, config_file_path
from ..config_service import (
    EDITABLE_FIELDS,
    ConfigError,
    effective_values,
    env_overrides,
    validate_settings,
    write_config_data,
)
from ..jobs import JobManager
from ..models import Job, JobStatus
from ..service import MirrorService, parse_refs
from .schemas import (
    AuditEntry,
    BackupRequest,
    ConfigRequest,
    ConfigSaveResponse,
    ConfigValidationResponse,
    LoginRequest,
    SessionResponse,
    WebUIConfigResponse,
    WebUITreeResponse,
)
from .state import WebUISession, WebUIState
from .tree import build_webui_tree

router = APIRouter(prefix="/api/v1/webui", tags=["webui"])
SESSION_COOKIE = "ollama_mirror_session"


def _state(request: Request) -> WebUIState:
    return request.app.state.webui


def _service(request: Request) -> MirrorService:
    return request.app.state.service


def _jobs(request: Request) -> JobManager:
    return request.app.state.jobs


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _client_info(request: Request) -> tuple[str, str]:
    ip = request.client.host if request.client else ""
    return ip, request.headers.get("user-agent", "")


def _cookie_token(request: Request) -> str:
    return request.cookies.get(SESSION_COOKIE, "")


async def current_session(request: Request) -> WebUISession:
    token = _cookie_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="WebUI login required")
    session = await asyncio.to_thread(_state(request).get_session, token)
    if session is None:
        raise HTTPException(status_code=401, detail="WebUI session expired or invalid")
    return session


async def write_session(request: Request, session: WebUISession = Depends(current_session)) -> WebUISession:
    csrf = request.headers.get("x-csrf-token", "")
    if not csrf or not hmac.compare_digest(csrf, session.csrf_token):
        raise HTTPException(status_code=403, detail="Invalid WebUI CSRF token")
    return session


def _session_response(session: WebUISession) -> dict[str, Any]:
    return SessionResponse(
        username=session.username,
        csrf_token=session.csrf_token,
        expires_at=session.expires_at,
    ).model_dump(mode="json")


@router.post("/auth/login")
async def login(request: Request, body: LoginRequest) -> JSONResponse:
    state = _state(request)
    ip, user_agent = _client_info(request)
    if await asyncio.to_thread(state.login_blocked, body.username, ip):
        raise HTTPException(status_code=429, detail="Too many failed logins; try again later")
    valid = await asyncio.to_thread(state.authenticate, body.username, body.key)
    if not valid:
        await asyncio.to_thread(
            state.audit,
            username=body.username,
            action="auth.login",
            detail="Login rejected",
            success=False,
            ip=ip,
            user_agent=user_agent,
        )
        raise HTTPException(status_code=401, detail="Invalid username or admin key")
    token, session = await asyncio.to_thread(state.create_session, body.username, ip, user_agent)
    await asyncio.to_thread(
        state.audit,
        username=body.username,
        action="auth.login",
        detail="Login succeeded",
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    response = JSONResponse(_session_response(session))
    settings = _settings(request)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.webui_session_ttl_hours * 3600,
        httponly=True,
        secure=settings.webui_cookie_secure,
        samesite="strict",
        path="/",
    )
    return response


@router.get("/auth/me")
async def me(session: WebUISession = Depends(current_session)) -> dict[str, Any]:
    return _session_response(session)


@router.post("/auth/logout")
async def logout(request: Request, session: WebUISession = Depends(write_session)) -> JSONResponse:
    token = _cookie_token(request)
    await asyncio.to_thread(_state(request).delete_session, token)
    ip, user_agent = _client_info(request)
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="auth.logout",
        detail="Logout",
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


def _config_display_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    if isinstance(value, dict):
        return ", ".join(f"{key}={item}" for key, item in value.items())
    return str(value)


def _config_response(settings: Settings) -> WebUIConfigResponse:
    values = effective_values(settings)
    fields = []
    for name, label in EDITABLE_FIELDS:
        annotation = Settings.model_fields[name].annotation
        fields.append(
            {
                "name": name,
                "label": label,
                "type": str(annotation),
                "value": _config_display_value(values.get(name)),
            }
        )
    return WebUIConfigResponse(path=str(config_file_path()), fields=fields, env_overrides=env_overrides())


@router.get("/config", response_model=WebUIConfigResponse)
async def config_get(
    request: Request, session: WebUISession = Depends(current_session)
) -> WebUIConfigResponse:
    response = _config_response(_settings(request))
    ip, user_agent = _client_info(request)
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="config.view",
        detail="Viewed editable configuration metadata",
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    return response


@router.post("/config/validate", response_model=ConfigValidationResponse)
async def config_validate(
    request: Request,
    body: ConfigRequest,
    check_network: bool = True,
    session: WebUISession = Depends(write_session),
) -> ConfigValidationResponse:
    ip, user_agent = _client_info(request)
    try:
        result = await validate_settings(body.values, check_network=check_network, path=config_file_path())
    except Exception as exc:
        await asyncio.to_thread(
            _state(request).audit,
            username=session.username,
            action="config.validate",
            detail=f"Validation crashed: {exc}",
            success=False,
            ip=ip,
            user_agent=user_agent,
        )
        raise HTTPException(status_code=400, detail=f"Validation failed: {exc}") from exc
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="config.validate",
        detail=f"fields={','.join(sorted(body.values))} valid={result.valid}",
        success=result.valid,
        ip=ip,
        user_agent=user_agent,
    )
    return ConfigValidationResponse(
        valid=result.valid,
        path=result.path,
        checks=[check.model_dump(mode="json") for check in result.checks],
    )


@router.post("/config", response_model=ConfigSaveResponse)
async def config_save(
    request: Request,
    body: ConfigRequest,
    session: WebUISession = Depends(write_session),
) -> ConfigSaveResponse:
    ip, user_agent = _client_info(request)
    try:
        path = await asyncio.to_thread(write_config_data, body.values, config_file_path(), False)
    except (ConfigError, OSError) as exc:
        await asyncio.to_thread(
            _state(request).audit,
            username=session.username,
            action="config.update",
            detail=f"Save failed: {exc}",
            success=False,
            ip=ip,
            user_agent=user_agent,
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="config.update",
        detail=f"fields={','.join(sorted(body.values))}",
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    return ConfigSaveResponse(
        path=str(path),
        restart_required=True,
        message="Saved. Restart ollama-mirror for changes to take effect.",
    )


@router.get("/tree", response_model=WebUITreeResponse)
async def tree(
    request: Request,
    refresh: bool = False,
    session: WebUISession = Depends(current_session),
) -> WebUITreeResponse:
    result = await build_webui_tree(_service(request), refresh=refresh)
    if refresh:
        ip, user_agent = _client_info(request)
        await asyncio.to_thread(
            _state(request).audit,
            username=session.username,
            action="catalog.refresh",
            detail="Refreshed catalog, mirror and deployment tree",
            success=not result.warnings,
            ip=ip,
            user_agent=user_agent,
        )
    return result


@router.get("/catalog/tags")
async def catalog_tags(
    request: Request,
    name: str = Query(min_length=1, max_length=255),
    session: WebUISession = Depends(current_session),
) -> list[dict[str, Any]]:
    tags = await _service(request).catalog_tags(name)
    ip, user_agent = _client_info(request)
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="catalog.tags",
        detail=name,
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    return [tag.model_dump(mode="json") for tag in tags]


@router.get("/jobs", response_model=list[Job])
async def jobs(request: Request, _session: WebUISession = Depends(current_session)) -> list[Job]:
    return _jobs(request).list_jobs()


@router.get("/audit", response_model=list[AuditEntry])
async def audit(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    _session: WebUISession = Depends(current_session),
) -> list[dict[str, Any]]:
    return await asyncio.to_thread(_state(request).list_audit, limit)


@router.post("/backup", response_model=Job)
async def backup(
    request: Request,
    body: BackupRequest,
    session: WebUISession = Depends(write_session),
) -> Job:
    service = _service(request)
    manager = _jobs(request)
    settings = _settings(request)
    refs = parse_refs(body.models, service.settings) if body.models else None
    exports = settings.state_dir / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    model_names = [ref.display_name for ref in refs] if refs else ["<all mirrored>"]

    async def runner(context: Any) -> dict[str, Any]:
        output = exports / f"{context.job_id}.tar"
        try:
            await service.backup_mirror(output, refs, verify=body.verify, progress=context.progress_callback)
        except Exception:
            output.unlink(missing_ok=True)
            raise
        return {
            "models": model_names,
            "archive": {
                "filename": f"ollama-mirror-backup-{context.job_id[:8]}.tar",
                "size_bytes": output.stat().st_size,
                "download_url": f"/api/v1/webui/backup/{context.job_id}/download",
            },
        }

    job = await manager.submit("webui.mirror.backup", model_names, runner)
    ip, user_agent = _client_info(request)
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="backup.create",
        detail=f"job={job.id} models={', '.join(model_names)} verify={body.verify}",
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    return job


@router.get("/backup/{job_id}/download")
async def download_backup(
    request: Request,
    job_id: str,
    session: WebUISession = Depends(current_session),
) -> FileResponse:
    job = _jobs(request).get(job_id)
    archive = (job.result or {}).get("archive", {}) if job else {}
    if job is None or job.kind != "webui.mirror.backup" or job.status != JobStatus.succeeded or not archive:
        raise HTTPException(status_code=404, detail="Backup archive not found")
    exports = (_settings(request).state_dir / "exports").resolve()
    path = (exports / f"{job.id}.tar").resolve()
    if path.parent != exports or not path.is_file():
        raise HTTPException(status_code=404, detail="Backup archive not found")
    ip, user_agent = _client_info(request)
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="backup.download",
        detail=f"job={job.id} bytes={path.stat().st_size}",
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    return FileResponse(
        path,
        filename=str(archive["filename"]),
        media_type="application/x-tar",
    )


@router.post("/restore", response_model=Job)
async def restore(
    request: Request,
    name: str = Query(default="backup.tar", min_length=1, max_length=255),
    session: WebUISession = Depends(write_session),
) -> Job:
    """Stream a restore archive to disk without buffering it in memory."""
    settings = _settings(request)
    state = _state(request)
    service = _service(request)
    manager = _jobs(request)
    archive_name = Path(name).name[:255] or "backup.tar"
    maximum = settings.webui_max_upload_bytes
    length_header = request.headers.get("content-length")
    try:
        declared_size = int(length_header) if length_header is not None else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid Content-Length") from exc
    if declared_size is not None and declared_size < 0:
        raise HTTPException(status_code=400, detail="Invalid Content-Length")
    if maximum and declared_size is not None and declared_size > maximum:
        raise HTTPException(status_code=413, detail="Restore archive exceeds upload limit")
    if declared_size is not None:
        free = shutil.disk_usage(settings.state_dir).free
        required = declared_size + settings.disk_space_reserve_bytes
        if free < required:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Not enough free space for the uploaded archive: need "
                    f"{required} bytes including reserve, {free} available"
                ),
            )

    uploads = settings.state_dir / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    upload_id = uuid.uuid4().hex
    temporary = uploads / f".{upload_id}.part"
    archive_path = uploads / f"{upload_id}.tar"
    size = 0
    sha256 = hashlib.sha256()
    next_disk_check = 64 * 1024 * 1024
    try:
        with temporary.open("wb") as handle:
            async for chunk in request.stream():
                if not chunk:
                    continue
                size += len(chunk)
                if declared_size is not None and size > declared_size:
                    raise HTTPException(status_code=400, detail="Upload exceeds declared Content-Length")
                if maximum and size > maximum:
                    raise HTTPException(status_code=413, detail="Restore archive exceeds upload limit")
                if size >= next_disk_check:
                    usage = await asyncio.to_thread(shutil.disk_usage, settings.state_dir)
                    if usage.free < settings.disk_space_reserve_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail="Upload would leave insufficient free disk space",
                        )
                    next_disk_check += 64 * 1024 * 1024
                sha256.update(chunk)
                await asyncio.to_thread(handle.write, chunk)
        if declared_size is not None and size != declared_size:
            raise HTTPException(
                status_code=400,
                detail=f"Upload truncated: expected {declared_size} bytes, got {size}",
            )
        os.replace(temporary, archive_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        archive_path.unlink(missing_ok=True)
        raise

    async def runner(context: Any) -> dict[str, Any]:
        try:
            results = await service.restore_mirror(archive_path, progress=context.progress_callback)
            return {
                "models": [item.model for item in results],
                "results": [item.model_dump(mode="json") for item in results],
                "upload": {
                    "filename": archive_name,
                    "size_bytes": size,
                    "sha256": sha256.hexdigest(),
                },
            }
        finally:
            archive_path.unlink(missing_ok=True)

    try:
        job = await manager.submit("webui.mirror.restore", [archive_name], runner)
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise
    ip, user_agent = _client_info(request)
    await asyncio.to_thread(
        state.audit,
        username=session.username,
        action="mirror.restore",
        detail=(f"job={job.id} archive={archive_name} bytes={size} sha256={sha256.hexdigest()}"),
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    return job


@router.post("/mirror", response_model=Job)
async def mirror(
    request: Request,
    body: ModelOperationRequest,
    session: WebUISession = Depends(write_session),
) -> Job:
    service = _service(request)
    manager = _jobs(request)
    refs = parse_refs(body.models, service.settings)

    async def runner(context: Any) -> dict[str, Any]:
        result = await service.pull_to_mirror(refs, progress=context.progress_callback, force=body.force)
        return {"models": [item.display_name for item in result]}

    job = await manager.submit("webui.mirror.pull", [ref.display_name for ref in refs], runner)
    ip, user_agent = _client_info(request)
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="mirror.pull",
        detail=f"job={job.id} models={', '.join(ref.display_name for ref in refs)}",
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    return job


@router.post("/import", response_model=Job)
async def import_models(
    request: Request,
    body: OllamaOperationRequest,
    session: WebUISession = Depends(write_session),
) -> Job:
    service = _service(request)
    manager = _jobs(request)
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

    job = await manager.submit("webui.mirror.import", [ref.display_name for ref in refs], runner)
    ip, user_agent = _client_info(request)
    await asyncio.to_thread(
        _state(request).audit,
        username=session.username,
        action="mirror.import",
        detail=(
            f"job={job.id} models={', '.join(ref.display_name for ref in refs)} targets={', '.join(targets)}"
        ),
        success=True,
        ip=ip,
        user_agent=user_agent,
    )
    return job
