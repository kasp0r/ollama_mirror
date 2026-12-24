"""Authenticated HTTP routes for the WebUI."""

from __future__ import annotations

import asyncio
import hmac
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ..api.schemas import ModelOperationRequest, OllamaOperationRequest
from ..config import Settings
from ..jobs import JobManager
from ..models import Job
from ..service import MirrorService, parse_refs
from .schemas import AuditEntry, LoginRequest, SessionResponse, WebUITreeResponse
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
