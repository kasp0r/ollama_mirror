"""Content-addressed mirror storage and offline restore.

Layout (compatible with Ollama's own model store)::

    <mirror_dir>/
      mirror-index.json
      blobs/sha256-<hex>
      manifests/<registry>/<namespace>/<model>/<tag>.json
      cache/

Blobs are shared between tags, writes are atomic, and the index is protected
by an advisory file lock so concurrent CLI/API/TUI processes do not corrupt
it.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import shutil
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import Settings
from .models import (
    MirrorBlob,
    MirrorIndex,
    MirrorModel,
    MirrorStats,
    ProgressEvent,
    VerificationResult,
    utcnow,
)
from .ollama import OllamaClient, OllamaError
from .progress import ProgressCallback, emit
from .references import ModelRef, blob_filename, digest_from_filename
from .registry import RegistryClient

MEDIA_MODEL = "application/vnd.ollama.image.model"
MEDIA_ADAPTER = "application/vnd.ollama.image.adapter"
MEDIA_TEMPLATE = "application/vnd.ollama.image.template"
MEDIA_LICENSE = "application/vnd.ollama.image.license"
MEDIA_PARAMS = "application/vnd.ollama.image.params"
MEDIA_SYSTEM = "application/vnd.ollama.image.system"


class MirrorError(RuntimeError):
    """Raised for mirror storage errors."""


class MirrorStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # ------------------------------------------------------------------ index
    def _read_index(self) -> MirrorIndex:
        path = self.settings.index_file
        if not path.exists():
            return MirrorIndex()
        try:
            return MirrorIndex.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise MirrorError(f"Cannot read mirror index {path}: {exc}") from exc

    def _write_index(self, index: MirrorIndex) -> None:
        path = self.settings.index_file
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(index.model_dump_json(indent=2), encoding="utf-8")
        os.replace(temporary, path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.settings.ensure_directories()
        with self.settings.index_lock_file.open("w") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def list_models(self) -> list[MirrorModel]:
        return sorted(self._read_index().models.values(), key=lambda item: item.display_name)

    def get(self, ref: ModelRef) -> MirrorModel | None:
        return self._read_index().models.get(ref.key)

    # ------------------------------------------------------------------ pull
    async def pull(
        self,
        ref: ModelRef,
        registry: RegistryClient,
        progress: ProgressCallback | None = None,
        force: bool = False,
    ) -> MirrorModel:
        """Mirror a model tag from the registry into the local store."""
        self.settings.ensure_directories()
        manifest = await registry.get_manifest(ref)
        existing = self.get(ref)
        if existing and existing.manifest_digest == manifest.digest and not force:
            complete = all(
                (self.settings.blobs_dir / blob_filename(blob.digest)).is_file()
                and (self.settings.blobs_dir / blob_filename(blob.digest)).stat().st_size == blob.size
                for blob in existing.blobs
            )
            if complete:
                emit(
                    progress,
                    ProgressEvent(
                        kind="status",
                        model=ref.display_name,
                        message=f"{ref.display_name} is already mirrored",
                    ),
                )
                return existing

        semaphore = asyncio.Semaphore(max(1, self.settings.max_concurrent_downloads))

        async def fetch(descriptor: Any) -> None:
            async with semaphore:
                destination = self.settings.blobs_dir / blob_filename(descriptor.digest)
                await registry.download_blob(ref, descriptor, destination, progress)

        await asyncio.gather(*(fetch(descriptor) for descriptor in manifest.descriptors))

        manifest_path = ref.manifest_path(self.settings.manifests_dir)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = manifest_path.with_name(f".{manifest_path.name}.{os.getpid()}.tmp")
        temporary.write_bytes(manifest.raw)
        os.replace(temporary, manifest_path)

        metadata: dict[str, Any] = {}
        if manifest.config is not None:
            config_path = self.settings.blobs_dir / blob_filename(manifest.config.digest)
            try:
                config = json.loads(config_path.read_text(encoding="utf-8"))
                metadata = {
                    key: config[key]
                    for key in ("model_format", "model_family", "model_type", "file_type", "architecture")
                    if key in config
                }
            except (OSError, ValueError):
                metadata = {}

        entry = MirrorModel(
            key=ref.key,
            name=ref.model,
            namespace=ref.namespace,
            tag=ref.tag,
            registry=ref.host,
            manifest_digest=manifest.digest,
            manifest_path=str(manifest_path.relative_to(self.settings.mirror_dir)),
            config_digest=manifest.config.digest if manifest.config else None,
            blobs=[
                MirrorBlob(digest=item.digest, size=item.size, media_type=item.media_type)
                for item in manifest.descriptors
            ],
            size_bytes=sum(item.size for item in manifest.descriptors),
            pulled_at=utcnow(),
            source="registry",
            metadata=metadata,
        )
        with self._locked():
            index = self._read_index()
            index.models[ref.key] = entry
            self._write_index(index)
        emit(
            progress,
            ProgressEvent(
                kind="status",
                model=ref.display_name,
                completed=entry.size_bytes,
                total=entry.size_bytes,
                message=f"mirrored {ref.display_name}",
            ),
        )
        return entry

    # ---------------------------------------------------------------- removal
    def remove(self, ref: ModelRef, gc: bool = True) -> bool:
        with self._locked():
            index = self._read_index()
            entry = index.models.get(ref.key)
            if entry is None:
                return False
            manifest_path = self._entry_manifest_path(entry)
            index.models.pop(ref.key, None)
            self._write_index(index)
        manifest_path.unlink(missing_ok=True)
        self._remove_empty_parents(manifest_path.parent)
        if gc:
            self.garbage_collect()
        return True

    def garbage_collect(self, grace_seconds: int = 3600) -> list[str]:
        """Delete blobs no longer referenced by any manifest in the index.

        Recently written blobs are kept for ``grace_seconds`` so a concurrent
        pull that has not updated the index yet cannot lose its downloads.
        """
        removed: list[str] = []
        with self._locked():
            index = self._read_index()
            referenced = {
                blob.digest
                for model in index.models.values()
                for blob in model.blobs
            }
            if not self.settings.blobs_dir.exists():
                return removed
            now = time.time()
            for path in self.settings.blobs_dir.iterdir():
                if not path.is_file() or ".part" in path.name:
                    continue
                try:
                    digest = digest_from_filename(path.name)
                except ValueError:
                    continue
                if digest in referenced:
                    continue
                if grace_seconds and now - path.stat().st_mtime < grace_seconds:
                    continue
                path.unlink(missing_ok=True)
                removed.append(digest)
        return removed

    def cleanup_partial_files(self) -> int:
        count = 0
        for path in self.settings.blobs_dir.glob("*.part*"):
            path.unlink(missing_ok=True)
            count += 1
        return count

    # -------------------------------------------------------------- verification
    def verify(
        self,
        ref: ModelRef | None = None,
        full: bool = True,
        progress: ProgressCallback | None = None,
    ) -> list[VerificationResult]:
        index = self._read_index()
        entries = [index.models[ref.key]] if ref is not None and ref.key in index.models else []
        if ref is not None and not entries:
            return [VerificationResult(key=ref.key, ok=False, manifest_ok=False)]
        if ref is None:
            entries = list(index.models.values())

        results: list[VerificationResult] = []
        for entry in entries:
            manifest_path = self._entry_manifest_path(entry)
            manifest_ok = manifest_path.is_file()
            missing: list[str] = []
            corrupt: list[str] = []
            for blob in entry.blobs:
                path = self.settings.blobs_dir / blob_filename(blob.digest)
                if not path.is_file():
                    missing.append(blob.digest)
                    continue
                if blob.size and path.stat().st_size != blob.size:
                    corrupt.append(blob.digest)
                    continue
                if full:
                    actual = "sha256:" + _sha256_file(path)
                    if actual != blob.digest:
                        corrupt.append(blob.digest)
            results.append(
                VerificationResult(
                    key=entry.key,
                    ok=manifest_ok and not missing and not corrupt,
                    manifest_ok=manifest_ok,
                    missing_blobs=missing,
                    corrupt_blobs=corrupt,
                )
            )
            emit(
                progress,
                ProgressEvent(
                    kind="verify",
                    model=entry.display_name,
                    completed=1,
                    total=1,
                    message="verified" if manifest_ok and not missing and not corrupt else "verification failed",
                ),
            )
        return results

    def stats(self) -> MirrorStats:
        index = self._read_index()
        referenced = {blob.digest for model in index.models.values() for blob in model.blobs}
        total = 0
        blob_count = 0
        for digest in referenced:
            path = self.settings.blobs_dir / blob_filename(digest)
            if path.is_file():
                total += path.stat().st_size
                blob_count += 1
        usage = shutil.disk_usage(self.settings.mirror_dir) if self.settings.mirror_dir.exists() else None
        return MirrorStats(
            model_count=len(index.models),
            blob_count=blob_count,
            total_bytes=total,
            free_bytes=usage.free if usage else None,
            total_disk_bytes=usage.total if usage else None,
            mirror_dir=str(self.settings.mirror_dir),
        )

    # ------------------------------------------------------------------ import
    async def import_model(
        self,
        ref: ModelRef,
        ollama: OllamaClient,
        progress: ProgressCallback | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Restore a mirrored model into a running Ollama daemon.

        This works without internet access and without write access to the
        daemon's model directory.
        """
        entry = self.get(ref)
        if entry is None:
            raise MirrorError(f"{ref.display_name} is not in the mirror")
        if not force:
            try:
                await ollama.show(entry.display_name)
                return {"status": "exists", "model": entry.display_name}
            except OllamaError as exc:
                if exc.status_code != 404:
                    raise

        manifest_path = self._entry_manifest_path(entry)
        if not manifest_path.is_file():
            raise MirrorError(f"Manifest for {entry.display_name} is missing from the mirror")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        layers = manifest.get("layers", [])

        for descriptor in [manifest.get("config"), *layers]:
            if not descriptor:
                continue
            digest = descriptor["digest"]
            path = self.settings.blobs_dir / blob_filename(digest)
            if not path.is_file():
                raise MirrorError(f"Blob {digest} for {entry.display_name} is missing from the mirror")
            if not await ollama.blob_exists(digest):
                await ollama.push_blob(digest, path, progress, model=entry.display_name)

        payload = self._create_payload(entry, layers)
        await ollama.create(payload, progress)
        return {"status": "created", "model": entry.display_name}

    def _create_payload(self, entry: MirrorModel, layers: list[dict[str, Any]]) -> dict[str, Any]:
        files: dict[str, str] = {}
        adapters: dict[str, str] = {}
        licenses: list[str] = []
        parameters: dict[str, Any] = {}
        template: str | None = None
        system: str | None = None
        model_index = 0
        adapter_index = 0

        for layer in layers:
            media_type = layer.get("mediaType", "")
            digest = layer["digest"]
            if media_type == MEDIA_MODEL:
                model_index += 1
                name = "model.gguf" if model_index == 1 else f"model-{model_index}.gguf"
                files[name] = digest
            elif media_type == MEDIA_ADAPTER:
                adapter_index += 1
                name = "adapter.gguf" if adapter_index == 1 else f"adapter-{adapter_index}.gguf"
                adapters[name] = digest
            elif media_type in {MEDIA_TEMPLATE, MEDIA_LICENSE, MEDIA_PARAMS, MEDIA_SYSTEM}:
                path = self.settings.blobs_dir / blob_filename(digest)
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError as exc:
                    raise MirrorError(f"Cannot read layer {digest}: {exc}") from exc
                if media_type == MEDIA_TEMPLATE:
                    template = text
                elif media_type == MEDIA_LICENSE:
                    licenses.append(text)
                elif media_type == MEDIA_SYSTEM:
                    system = text
                elif media_type == MEDIA_PARAMS:
                    try:
                        value = json.loads(text)
                        if isinstance(value, dict):
                            parameters.update(value)
                    except ValueError:
                        pass

        if not files:
            raise MirrorError(f"{entry.display_name} has no model layer and cannot be imported")

        payload: dict[str, Any] = {"model": entry.display_name, "files": files}
        if adapters:
            payload["adapters"] = adapters
        if template:
            payload["template"] = template
        if licenses:
            payload["license"] = licenses
        if parameters:
            payload["parameters"] = parameters
        if system:
            payload["system"] = system
        return payload

    def _entry_manifest_path(self, entry: MirrorModel) -> Path:
        """Resolve a manifest path from the index and confine it to the mirror."""
        root = self.settings.manifests_dir.resolve()
        path = (self.settings.mirror_dir / entry.manifest_path).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise MirrorError(f"Manifest path for {entry.display_name} escapes the mirror") from exc
        return path

    def _remove_empty_parents(self, path: Path) -> None:
        root = self.settings.manifests_dir
        while path != root and root in path.parents:
            try:
                path.rmdir()
            except OSError:
                break
            path = path.parent


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_refs(values: Iterable[str], default_host: str = "registry.ollama.ai") -> list[ModelRef]:
    from .references import parse_model_ref

    return [parse_model_ref(value, default_host=default_host) for value in values]