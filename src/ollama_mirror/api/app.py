"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import RequestResponseEndpoint

from .. import __version__
from ..catalog import CatalogError
from ..config import Settings, get_settings
from ..jobs import JobManager
from ..mirror import MirrorError
from ..ollama import OllamaError
from ..registry import ModelNotFoundError, RegistryError
from ..service import MirrorService
from .routes import router, ws_router

logger = logging.getLogger(__name__)
WEBUI_STATIC = Path(__file__).parent.parent / "webui" / "static"
WEBUI_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'"
)


def _validate_api_security(settings: Settings) -> None:
    try:
        loopback = ipaddress.ip_address(settings.api_host).is_loopback
    except ValueError:
        loopback = settings.api_host.lower() == "localhost"
    if not loopback and not settings.api_auth_required:
        if not settings.api_allow_insecure_remote:
            raise RuntimeError(
                "Refusing an unauthenticated non-loopback API bind. Set "
                "api_auth_required=true (recommended) or explicitly set "
                "api_allow_insecure_remote=true on a trusted network."
            )
    elif not loopback:
        logger.warning(
            "API listening on %s; use TLS to protect admin keys and sessions",
            settings.api_host,
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    _validate_api_security(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.ensure_directories()
        app.state.settings = settings
        app.state.service = MirrorService(settings)
        app.state.jobs = JobManager()
        if settings.webui_enabled or settings.api_auth_required:
            from ..webui.state import WebUIState

            app.state.webui = await asyncio.to_thread(WebUIState, settings)
            admin_key = await asyncio.to_thread(app.state.webui.bootstrap_admin)
            if admin_key:
                logger.warning(
                    "Admin key generated for 'admin' (WebUI login/API Bearer): %s "
                    "(shown once; use 'ollama-mirror webui reset-key' to replace it)",
                    admin_key,
                )
        try:
            yield
        finally:
            await app.state.jobs.shutdown()

    app = FastAPI(
        title="Ollama Mirror API",
        version=__version__,
        description="Mirror the Ollama open model library and restore models offline.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    if settings.api_cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.api_cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.include_router(router)
    app.include_router(ws_router)
    if settings.webui_enabled:
        from ..webui.routes import router as webui_router

        app.include_router(webui_router)
        app.mount(
            "/webui/assets",
            StaticFiles(directory=WEBUI_STATIC),
            name="webui-assets",
        )

        @app.get("/webui", include_in_schema=False)
        @app.get("/webui/", include_in_schema=False)
        @app.get("/webui/login", include_in_schema=False)
        async def webui_index() -> FileResponse:
            return FileResponse(WEBUI_STATIC / "index.html", headers={"Cache-Control": "no-store"})

        @app.middleware("http")
        async def webui_security_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
            response = await call_next(request)
            path = request.url.path
            if path.startswith(("/webui", "/api/v1/webui")):
                response.headers["Cache-Control"] = "no-store"
                response.headers["Content-Security-Policy"] = WEBUI_CSP
                response.headers["X-Content-Type-Options"] = "nosniff"
                response.headers["X-Frame-Options"] = "DENY"
                response.headers["Referrer-Policy"] = "no-referrer"
                response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
            return response

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.exception_handler(ValueError)
    async def _value_error(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(ModelNotFoundError)
    async def _not_found(_request: Request, exc: ModelNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(MirrorError)
    async def _mirror_error(_request: Request, exc: MirrorError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(OllamaError)
    async def _ollama_error(_request: Request, exc: OllamaError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(RegistryError)
    async def _registry_error(_request: Request, exc: RegistryError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(CatalogError)
    async def _catalog_error(_request: Request, exc: CatalogError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    return app


app = create_app()
