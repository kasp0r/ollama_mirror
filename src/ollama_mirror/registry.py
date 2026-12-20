"""Client for the Ollama OCI-compatible model registry.

The public registry at ``registry.ollama.ai`` serves model manifests and
content-addressed blobs without requiring a local Ollama daemon.  Mirroring
through the registry avoids duplicating models in the daemon's storage.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .config import Settings
from .models import ProgressEvent
from .progress import ProgressCallback, emit
from .references import ModelRef, blob_filename

MANIFEST_ACCEPT = ", ".join(
    [
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/json",
    ]
)
USER_AGENT = "ollama-mirror/0.1 (+https://github.com/kasp0r/ollama_mirror)"


class RegistryError(RuntimeError):
    """Raised when the registry cannot satisfy a request."""


class ModelNotFoundError(RegistryError):
    """Raised when a model tag does not exist in the registry."""


class ChecksumError(RegistryError):
    """Raised when a downloaded blob does not match its digest."""


class Descriptor(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    media_type: str = Field(default="", alias="mediaType")
    digest: str
    size: int = 0


class Manifest(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    raw: bytes
    digest: str
    config: Descriptor | None = None
    layers: list[Descriptor] = Field(default_factory=list)

    @property
    def descriptors(self) -> list[Descriptor]:
        result = list(self.layers)
        if self.config is not None:
            result.append(self.config)
        return result

    def as_dict(self) -> dict[str, Any]:
        return json.loads(self.raw)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class RegistryClient:
    """Async client for an Ollama-compatible registry."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None

    async def __aenter__(self) -> RegistryClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                follow_redirects=True,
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
            raise RuntimeError("RegistryClient must be used as an async context manager")
        return self._client

    async def get_manifest(self, ref: ModelRef) -> Manifest:
        url = ref.manifest_url(self._base_url(ref))
        try:
            response = await self.client.get(url, headers={"Accept": MANIFEST_ACCEPT})
        except httpx.HTTPError as exc:
            raise RegistryError(f"Failed to fetch manifest for {ref.display_name}: {exc}") from exc
        if response.status_code == 404:
            raise ModelNotFoundError(f"Model {ref.display_name} was not found in the registry")
        if response.status_code != 200:
            raise RegistryError(
                f"Manifest request for {ref.display_name} failed with HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        raw = response.content
        try:
            payload = json.loads(raw)
            actual_digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            if ref.digest and actual_digest != ref.digest:
                raise ChecksumError(
                    f"Manifest digest mismatch for {ref.display_name}: "
                    f"expected {ref.digest}, got {actual_digest}"
                )
            manifest = Manifest(
                raw=raw,
                digest=actual_digest,
                config=Descriptor.model_validate(payload["config"]) if payload.get("config") else None,
                layers=[Descriptor.model_validate(item) for item in payload.get("layers", [])],
            )
        except (ValueError, KeyError) as exc:
            raise RegistryError(f"Invalid manifest returned for {ref.display_name}: {exc}") from exc
        return manifest

    async def download_blob(
        self,
        ref: ModelRef,
        descriptor: Descriptor,
        destination: Path,
        progress: ProgressCallback | None = None,
    ) -> Path:
        """Download a blob to ``destination`` with resume and checksum validation."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() and destination.stat().st_size == descriptor.size:
            self._emit_already_present(ref, descriptor, progress)
            return destination

        # Serialize downloads of the same blob across processes.  The fixed
        # .part filename lets a later process resume an interrupted download.
        self.settings.locks_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.settings.locks_dir / f"{blob_filename(descriptor.digest)}.lock"
        async with _AsyncFileLock(lock_path):
            if destination.exists() and destination.stat().st_size == descriptor.size:
                self._emit_already_present(ref, descriptor, progress)
                return destination
            attempts = max(1, self.settings.download_retries)
            last_error: Exception | None = None
            for attempt in range(attempts):
                try:
                    return await self._download_once(ref, descriptor, destination, progress)
                except ChecksumError:
                    raise
                except ModelNotFoundError:
                    raise
                except (httpx.HTTPError, RegistryError) as exc:
                    last_error = exc
                    if attempt + 1 < attempts:
                        await asyncio.sleep(min(2**attempt, 10))
            assert last_error is not None
            raise RegistryError(
                f"Failed to download {descriptor.digest} for {ref.display_name}: {last_error}"
            )

    @staticmethod
    def _emit_already_present(
        ref: ModelRef, descriptor: Descriptor, progress: ProgressCallback | None
    ) -> None:
        emit(
            progress,
            ProgressEvent(
                kind="download",
                model=ref.display_name,
                digest=descriptor.digest,
                completed=descriptor.size,
                total=descriptor.size,
                message="already mirrored",
            ),
        )

    async def _download_once(
        self,
        ref: ModelRef,
        descriptor: Descriptor,
        destination: Path,
        progress: ProgressCallback | None,
    ) -> Path:
        part = destination.with_name(f"{destination.name}.part")
        offset = part.stat().st_size if part.exists() else 0
        if descriptor.size and offset > descriptor.size:
            part.unlink(missing_ok=True)
            offset = 0

        headers = {"Accept": "application/octet-stream"}
        if offset:
            headers["Range"] = f"bytes={offset}-"

        url = ref.blob_url(self._base_url(ref), descriptor.digest)
        async with self.client.stream("GET", url, headers=headers, timeout=None) as response:
            if response.status_code == 404:
                raise ModelNotFoundError(f"Blob {descriptor.digest} is missing from the registry")
            if response.status_code not in (200, 206):
                raise RegistryError(f"Blob request failed with HTTP {response.status_code}")
            if response.status_code == 206 and offset:
                content_range = response.headers.get("Content-Range", "")
                if not content_range.startswith(f"bytes {offset}-"):
                    part.unlink(missing_ok=True)
                    raise RegistryError(
                        f"Registry resumed {descriptor.digest} from an unexpected offset"
                    )
            if response.status_code == 200 and offset:
                # Server ignored the Range header: restart the partial file.
                offset = 0
            mode = "ab" if offset and response.status_code == 206 else "wb"
            total = descriptor.size or _response_total(response, offset)
            completed = offset
            emit(
                progress,
                ProgressEvent(
                    kind="download",
                    model=ref.display_name,
                    digest=descriptor.digest,
                    completed=completed,
                    total=total,
                    message="downloading",
                ),
            )
            with part.open(mode) as handle:
                async for chunk in response.aiter_bytes(self.settings.download_chunk_size):
                    await asyncio.to_thread(handle.write, chunk)
                    completed += len(chunk)
                    emit(
                        progress,
                        ProgressEvent(
                            kind="download",
                            model=ref.display_name,
                            digest=descriptor.digest,
                            completed=completed,
                            total=total,
                            message="downloading",
                        ),
                    )

        actual_digest = "sha256:" + await asyncio.to_thread(_sha256_file, part)
        if actual_digest != descriptor.digest:
            part.unlink(missing_ok=True)
            raise ChecksumError(
                f"Checksum mismatch for {descriptor.digest}: downloaded content is {actual_digest}"
            )
        os.replace(part, destination)
        emit(
            progress,
            ProgressEvent(
                kind="download",
                model=ref.display_name,
                digest=descriptor.digest,
                completed=descriptor.size,
                total=descriptor.size,
                message="downloaded",
            ),
        )
        return destination

    def _base_url(self, ref: ModelRef) -> str:
        configured = urlparse(self.settings.registry_url)
        if ref.host == configured.netloc:
            return self.settings.registry_url
        scheme = "http" if ref.host.startswith(("localhost", "127.0.0.1")) else "https"
        return f"{scheme}://{ref.host}"

    @staticmethod
    def blob_destination(settings: Settings, digest: str) -> Path:
        return settings.blobs_dir / blob_filename(digest)


def _response_total(response: httpx.Response, offset: int) -> int:
    content_range = response.headers.get("Content-Range", "")
    if "/" in content_range:
        total = content_range.rsplit("/", 1)[-1]
        if total.isdigit():
            return int(total)
    length = response.headers.get("Content-Length")
    if length and length.isdigit():
        return int(length) + offset
    return 0


class _AsyncFileLock:
    """A small async wrapper around an advisory ``flock`` lock."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: TextIO | None = None

    async def __aenter__(self) -> _AsyncFileLock:
        handle = self.path.open("w")
        self._handle = handle
        await asyncio.to_thread(fcntl.flock, handle.fileno(), fcntl.LOCK_EX)
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        handle = self._handle
        if handle is not None:
            await asyncio.to_thread(fcntl.flock, handle.fileno(), fcntl.LOCK_UN)
            handle.close()
            self._handle = None
