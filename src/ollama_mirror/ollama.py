"""Async client for an existing Ollama daemon.

The daemon API is used for local model discovery, online pulls and, most
importantly, offline restores.  Restores upload the mirrored blobs through
``POST /api/blobs/<digest>`` and then create the model with ``/api/create``,
so they work even when the daemon's model directory is not writable by this
process.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx

from .config import Settings
from .models import LocalModel, ProgressEvent
from .progress import ProgressCallback, emit

USER_AGENT = "ollama-mirror/0.1"


class OllamaError(RuntimeError):
    """Raised when the Ollama daemon returns an error."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OllamaClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None

    async def __aenter__(self) -> OllamaClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.settings.request_timeout_seconds),
                headers={"User-Agent": USER_AGENT},
            )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("OllamaClient must be used as an async context manager")
        return self._client

    def url(self, path: str) -> str:
        return f"{self.settings.ollama_host}{path}"

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self.client.request(method, self.url(path), **kwargs)
        except httpx.HTTPError as exc:
            raise OllamaError(f"Ollama {path} request failed: {exc}") from exc

    async def version(self) -> str:
        response = await self._request("GET", "/api/version")
        if response.status_code != 200:
            raise OllamaError(f"Ollama returned HTTP {response.status_code}", response.status_code)
        return str(response.json().get("version", "unknown"))

    async def is_available(self) -> bool:
        try:
            await self.version()
            return True
        except (OllamaError, httpx.HTTPError, ValueError):
            return False

    async def list_models(self) -> list[LocalModel]:
        response = await self._request("GET", "/api/tags")
        if response.status_code != 200:
            raise OllamaError(f"Failed to list models: HTTP {response.status_code}", response.status_code)
        models = []
        for item in response.json().get("models", []):
            models.append(LocalModel.model_validate(item))
        return models

    async def show(self, name: str) -> dict[str, Any]:
        response = await self._request("POST", "/api/show", json={"model": name})
        if response.status_code == 404:
            raise OllamaError(f"Model {name} is not installed", 404)
        if response.status_code != 200:
            raise OllamaError(f"Failed to show {name}: HTTP {response.status_code}", response.status_code)
        return response.json()

    async def delete(self, name: str) -> None:
        response = await self._request("DELETE", "/api/delete", json={"model": name})
        if response.status_code not in (200, 204):
            raise OllamaError(f"Failed to delete {name}: HTTP {response.status_code}", response.status_code)

    async def pull(self, name: str, progress: ProgressCallback | None = None) -> None:
        """Ask the daemon to pull a model from the internet."""
        await self._stream_operation(
            "/api/pull",
            {"model": name, "stream": True},
            ProgressEvent(kind="pull", model=name, message="starting"),
            progress,
        )

    async def create(self, payload: dict[str, Any], progress: ProgressCallback | None = None) -> None:
        """Create a model from previously uploaded blobs."""
        body = dict(payload)
        body["stream"] = True
        await self._stream_operation(
            "/api/create",
            body,
            ProgressEvent(kind="create", model=str(body.get("model", "")), message="creating"),
            progress,
        )

    async def _stream_operation(
        self,
        path: str,
        payload: dict[str, Any],
        template: ProgressEvent,
        progress: ProgressCallback | None,
    ) -> None:
        try:
            async with self.client.stream(
                "POST", self.url(path), json=payload, timeout=None
            ) as response:
                if response.status_code != 200:
                    detail = (await response.aread()).decode("utf-8", "replace")[:300]
                    raise OllamaError(
                        f"Ollama {path} failed with HTTP {response.status_code}: {detail}",
                        response.status_code,
                    )
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if data.get("error"):
                        raise OllamaError(str(data["error"]))
                    emit(
                        progress,
                        template.model_copy(
                            update={
                                "completed": int(data.get("completed") or 0),
                                "total": int(data.get("total") or 0),
                                "message": str(data.get("status") or template.message),
                            }
                        ),
                    )
        except httpx.HTTPError as exc:
            raise OllamaError(f"Ollama {path} request failed: {exc}") from exc

    async def blob_exists(self, digest: str) -> bool:
        response = await self._request("HEAD", f"/api/blobs/{digest}")
        if response.status_code == 200:
            return True
        if response.status_code == 404:
            return False
        raise OllamaError(f"Blob check failed with HTTP {response.status_code}", response.status_code)

    async def push_blob(
        self,
        digest: str,
        path: Path,
        progress: ProgressCallback | None = None,
        model: str | None = None,
    ) -> None:
        size = path.stat().st_size
        completed = 0

        async def content() -> AsyncIterator[bytes]:
            nonlocal completed
            with path.open("rb") as handle:
                while True:
                    chunk = await asyncio.to_thread(handle.read, self.settings.download_chunk_size)
                    if not chunk:
                        break
                    completed += len(chunk)
                    emit(
                        progress,
                        ProgressEvent(
                            kind="upload",
                            model=model,
                            digest=digest,
                            completed=completed,
                            total=size,
                            message="uploading to daemon",
                        ),
                    )
                    yield chunk

        headers = {"Content-Type": "application/octet-stream", "Content-Length": str(size)}
        try:
            response = await self.client.post(
                self.url(f"/api/blobs/{digest}"),
                content=content(),
                headers=headers,
                timeout=None,
            )
        except httpx.HTTPError as exc:
            raise OllamaError(f"Failed to upload blob {digest}: {exc}") from exc
        if response.status_code not in (200, 201):
            raise OllamaError(
                f"Blob upload failed with HTTP {response.status_code}: {response.text[:200]}",
                response.status_code,
            )