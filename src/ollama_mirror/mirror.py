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
import io
import json
import os
import shutil
import tarfile
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import IO, Any

from . import __version__
from .config import Settings, config_file_path, resolve_ollama_models_dir
from .models import (
    BackupFile,
    BackupMetadata,
    MirrorBlob,
    MirrorIndex,
    MirrorModel,
    MirrorStats,
    ProgressEvent,
    TransferResult,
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
        temporary = _temporary_path(path)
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

        self._preflight_disk_space(manifest.descriptors, progress)

        semaphore = asyncio.Semaphore(max(1, self.settings.max_concurrent_downloads))

        async def fetch(descriptor: Any) -> None:
            async with semaphore:
                destination = self.settings.blobs_dir / blob_filename(descriptor.digest)
                await registry.download_blob(ref, descriptor, destination, progress)

        await asyncio.gather(*(fetch(descriptor) for descriptor in manifest.descriptors))

        manifest_path = ref.manifest_path(self.settings.manifests_dir)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = _temporary_path(manifest_path)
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
            digest=ref.digest,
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

    def _preflight_disk_space(
        self, descriptors: Iterable[Any], progress: ProgressCallback | None = None
    ) -> None:
        """Estimate bytes still required before starting registry downloads."""
        required = 0
        unknown_sizes = 0
        seen: set[str] = set()
        for descriptor in descriptors:
            if descriptor.digest in seen:
                continue
            seen.add(descriptor.digest)
            destination = self.settings.blobs_dir / blob_filename(descriptor.digest)
            if destination.exists() and destination.stat().st_size == descriptor.size:
                continue
            part = destination.with_name(f"{destination.name}.part")
            offset = part.stat().st_size if part.exists() else 0
            if descriptor.size and offset > descriptor.size:
                offset = 0
            if descriptor.size:
                required += max(0, descriptor.size - offset)
            else:
                unknown_sizes += 1
        if unknown_sizes:
            emit(
                progress,
                ProgressEvent(
                    kind="status",
                    message=(
                        f"{unknown_sizes} blob(s) have unknown size; disk preflight covers known sizes only"
                    ),
                ),
            )
        if not required:
            return
        usage = shutil.disk_usage(self.settings.blobs_dir)
        reserve = self.settings.disk_space_reserve_bytes
        needed = required + reserve
        if usage.free < needed:
            raise MirrorError(
                f"Insufficient disk space for download: need {required / 1e9:.2f} GB "
                f"plus {reserve / 1e9:.2f} GB reserve, "
                f"but only {usage.free / 1e9:.2f} GB is free"
            )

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
            referenced = {blob.digest for model in index.models.values() for blob in model.blobs}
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

    def cleanup_partial_files(self, grace_seconds: int = 3600) -> int:
        count = 0
        now = time.time()
        for path in self.settings.blobs_dir.glob("*.part*"):
            if grace_seconds and now - path.stat().st_mtime < grace_seconds:
                continue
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
            result = self._verify_entry(entry, full=full)
            results.append(result)
            emit(
                progress,
                ProgressEvent(
                    kind="verify",
                    model=entry.display_name,
                    completed=1,
                    total=1,
                    message="verified" if result.ok else "verification failed",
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
        usage = _disk_usage(self.settings.mirror_dir)
        ollama_path = resolve_ollama_models_dir(self.settings)
        ollama_usage = _disk_usage(ollama_path) if ollama_path is not None else None
        return MirrorStats(
            model_count=len(index.models),
            blob_count=blob_count,
            total_bytes=total,
            free_bytes=usage.free if usage else None,
            total_disk_bytes=usage.total if usage else None,
            used_disk_bytes=(usage.total - usage.free) if usage else None,
            mirror_dir=str(self.settings.mirror_dir),
            ollama_models_dir=str(ollama_path) if ollama_path is not None else None,
            ollama_disk_total_bytes=ollama_usage.total if ollama_usage else None,
            ollama_disk_free_bytes=ollama_usage.free if ollama_usage else None,
            ollama_disk_used_bytes=(ollama_usage.total - ollama_usage.free if ollama_usage else None),
        )

    # --------------------------------------------------------- backup/sharing
    def backup(
        self,
        output: Path,
        refs: list[ModelRef] | None = None,
        force: bool = False,
        verify: bool = False,
        progress: ProgressCallback | None = None,
    ) -> Path:
        """Write a portable, verified backup archive of selected models.

        The archive contains an index, manifests and content-addressed blobs.
        It does not contain catalog caches, locks or partial downloads.
        """
        self.settings.ensure_directories()
        output = output.expanduser()
        if output.is_dir():
            raise MirrorError(f"Backup output {output} is a directory")
        protected_paths = {
            self.settings.index_file.resolve(),
            self.settings.index_lock_file.resolve(),
            self.settings.webui_database.resolve(),
            config_file_path().resolve(),
        }
        if output.resolve() in protected_paths:
            raise MirrorError("Backup output must not overwrite mirror metadata or configuration")
        in_internal_directory = any(
            _path_within(output, directory)
            for directory in (
                self.settings.blobs_dir,
                self.settings.manifests_dir,
                self.settings.cache_dir,
                self.settings.locks_dir,
                self.settings.state_dir,
            )
        )
        in_webui_exports = _path_within(output, self.settings.state_dir / "exports")
        if in_internal_directory and not in_webui_exports:
            raise MirrorError("Backup output must not be inside internal mirror directories")
        if output.exists() and not force:
            raise MirrorError(f"Backup archive {output} already exists; use --force to overwrite")

        index = self._read_index()
        entries = self._select_entries(index, refs)
        if verify:
            for entry in entries:
                result = self._verify_entry(entry, full=True)
                if not result.ok:
                    raise MirrorError(f"Cannot back up {entry.display_name}: verification failed")

        subset = MirrorIndex(models={entry.key: entry for entry in entries})
        index_bytes = subset.model_dump_json(indent=2).encode()
        inventory: list[BackupFile] = [
            BackupFile(
                path="index.json",
                size=len(index_bytes),
                sha256=hashlib.sha256(index_bytes).hexdigest(),
            )
        ]
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = _temporary_path(output)
        mode: Any = "w:gz" if output.suffix in {".gz", ".tgz"} else "w"
        try:
            with tarfile.open(temporary, mode) as archive:
                _tar_add_bytes(archive, "index.json", index_bytes)
                seen_paths = {"index.json"}
                for entry in entries:
                    manifest_path = self._entry_manifest_path(entry)
                    if not manifest_path.is_file():
                        raise MirrorError(f"Manifest for {entry.display_name} is missing")
                    manifest_data = manifest_path.read_bytes()
                    manifest_sha256 = hashlib.sha256(manifest_data).hexdigest()
                    if manifest_sha256 != entry.manifest_digest.removeprefix("sha256:"):
                        raise MirrorError(
                            f"Manifest for {entry.display_name} is corrupt; "
                            "run 'mirror verify' before backing up"
                        )
                    _tar_add_bytes(archive, entry.manifest_path, manifest_data)
                    inventory.append(
                        BackupFile(
                            path=entry.manifest_path,
                            size=len(manifest_data),
                            sha256=manifest_sha256,
                        )
                    )
                    seen_paths.add(entry.manifest_path)
                    for blob in entry.blobs:
                        blob_path = f"blobs/{blob_filename(blob.digest)}"
                        if blob_path in seen_paths:
                            continue
                        seen_paths.add(blob_path)
                        path = self.settings.blobs_dir / blob_filename(blob.digest)
                        if not path.is_file():
                            raise MirrorError(f"Blob {blob.digest} for {entry.display_name} is missing")
                        archive.add(path, arcname=blob_path, recursive=False)
                        inventory.append(
                            BackupFile(
                                path=blob_path,
                                size=blob.size,
                                sha256=blob.digest.removeprefix("sha256:"),
                            )
                        )
                        emit(
                            progress,
                            ProgressEvent(
                                kind="backup",
                                model=entry.display_name,
                                digest=blob.digest,
                                completed=blob.size,
                                total=blob.size,
                                message=f"backed up {entry.display_name}",
                            ),
                        )
                metadata = BackupMetadata(
                    tool_version=__version__,
                    models=[entry.key for entry in entries],
                    files=inventory,
                )
                _tar_add_bytes(archive, "backup.json", metadata.model_dump_json(indent=2).encode())
            os.replace(temporary, output)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return output

    def restore(
        self,
        archive_path: Path,
        refs: list[ModelRef] | None = None,
        force: bool = False,
        progress: ProgressCallback | None = None,
    ) -> list[TransferResult]:
        """Restore models from a portable backup archive into this mirror."""
        self.settings.ensure_directories()
        archive_path = archive_path.expanduser()
        if not archive_path.is_file():
            raise MirrorError(f"Backup archive {archive_path} does not exist")

        with tarfile.open(archive_path, "r:*") as archive:
            members = self._validate_backup_archive(archive)
            metadata = BackupMetadata.model_validate_json(_read_tar_member(archive, members, "backup.json"))
            if metadata.format_version > 1:
                raise MirrorError(
                    f"Backup format {metadata.format_version} is newer than supported version 1"
                )
            index_bytes = _read_tar_member(archive, members, "index.json")
            archived_index = MirrorIndex.model_validate_json(index_bytes)
            self._validate_archive_contents(members, archived_index, metadata.files, index_bytes)
            entries = self._select_entries(archived_index, refs)
            for entry in entries:
                self._validate_entry(entry, members)

            local_index = self._read_index()
            results: list[TransferResult] = []
            to_commit: dict[str, MirrorModel] = {}
            for entry in entries:
                existing = local_index.models.get(entry.key)
                if (
                    existing is not None
                    and existing.manifest_digest == entry.manifest_digest
                    and self._entry_complete(existing, full=True)
                    and not force
                ):
                    results.append(
                        TransferResult(
                            key=entry.key,
                            model=entry.display_name,
                            reference=_entry_reference(entry),
                            status="skipped",
                        )
                    )
                    continue
                if existing is not None and existing.manifest_digest != entry.manifest_digest and not force:
                    raise MirrorError(
                        f"{entry.display_name} already exists with different content "
                        "(use force to replace it)"
                    )
                self._restore_entry(archive, members, entry, progress)
                to_commit[entry.key] = entry
                results.append(
                    TransferResult(
                        key=entry.key,
                        model=entry.display_name,
                        reference=_entry_reference(entry),
                        status="replaced" if existing is not None else "restored",
                    )
                )

        if to_commit:
            with self._locked():
                index = self._read_index()
                index.models.update(to_commit)
                self._write_index(index)
        return results

    def copy_from(
        self,
        source_dir: Path,
        refs: list[ModelRef] | None = None,
        force: bool = False,
        progress: ProgressCallback | None = None,
    ) -> list[TransferResult]:
        """Copy models from another mirror directory into this mirror."""
        self.settings.ensure_directories()
        source_dir = source_dir.expanduser().resolve()
        if source_dir == self.settings.mirror_dir.resolve():
            raise MirrorError("Source and destination mirrors are the same directory")
        if not (source_dir / "mirror-index.json").is_file():
            raise MirrorError(f"{source_dir} is not an ollama-mirror directory")
        source_settings = self.settings.model_copy(update={"mirror_dir": source_dir})
        source = MirrorStore(source_settings)
        source_index = source._read_index()
        entries = source._select_entries(source_index, refs)

        local_index = self._read_index()
        results: list[TransferResult] = []
        to_commit: dict[str, MirrorModel] = {}
        for entry in entries:
            existing = local_index.models.get(entry.key)
            if (
                existing is not None
                and existing.manifest_digest == entry.manifest_digest
                and self._entry_complete(existing, full=True)
                and not force
            ):
                results.append(
                    TransferResult(
                        key=entry.key,
                        model=entry.display_name,
                        reference=_entry_reference(entry),
                        status="skipped",
                    )
                )
                continue
            if existing is not None and existing.manifest_digest != entry.manifest_digest and not force:
                raise MirrorError(
                    f"{entry.display_name} already exists with different content (use force to replace it)"
                )
            source_manifest = source._entry_manifest_path(entry)
            if not source_manifest.is_file():
                raise MirrorError(f"Manifest for {entry.display_name} is missing in {source_dir}")
            source_blobs = {
                blob.digest: source.settings.blobs_dir / blob_filename(blob.digest) for blob in entry.blobs
            }
            for digest, source_blob in source_blobs.items():
                if not source_blob.is_file():
                    raise MirrorError(f"Blob {digest} is missing in {source_dir}")
            self._write_manifest(entry, source_manifest.read_bytes())
            for blob in entry.blobs:
                with source_blobs[blob.digest].open("rb") as handle:
                    self._copy_verified_stream(
                        handle,
                        self.settings.blobs_dir / blob_filename(blob.digest),
                        blob.digest,
                        blob.size,
                        entry.display_name,
                        "copy",
                        progress,
                    )
            to_commit[entry.key] = entry
            results.append(
                TransferResult(
                    key=entry.key,
                    model=entry.display_name,
                    reference=_entry_reference(entry),
                    status="replaced" if existing is not None else "copied",
                )
            )

        if to_commit:
            with self._locked():
                index = self._read_index()
                index.models.update(to_commit)
                self._write_index(index)
        return results

    def _select_entries(self, index: MirrorIndex, refs: list[ModelRef] | None) -> list[MirrorModel]:
        if not refs:
            return sorted(index.models.values(), key=lambda item: item.display_name)
        entries: list[MirrorModel] = []
        seen: set[str] = set()
        for ref in refs:
            entry = index.models.get(ref.key)
            if entry is None:
                raise MirrorError(f"{ref.display_name} is not in the mirror")
            if entry.key not in seen:
                entries.append(entry)
                seen.add(entry.key)
        return entries

    def _entry_complete(self, entry: MirrorModel, full: bool = False) -> bool:
        manifest_path = self._entry_manifest_path(entry)
        if not manifest_path.is_file():
            return False
        if full and "sha256:" + _sha256_file(manifest_path) != entry.manifest_digest:
            return False
        for blob in entry.blobs:
            path = self.settings.blobs_dir / blob_filename(blob.digest)
            if not path.is_file():
                return False
            if blob.size and path.stat().st_size != blob.size:
                return False
            if full and "sha256:" + _sha256_file(path) != blob.digest:
                return False
        return True

    def _validate_entry(self, entry: MirrorModel, members: dict[str, tarfile.TarInfo]) -> None:
        self._entry_manifest_path(entry)  # validate the path before using it
        if entry.manifest_path not in members:
            raise MirrorError(f"Archive is missing manifest {entry.manifest_path}")
        for blob in entry.blobs:
            name = f"blobs/{blob_filename(blob.digest)}"
            if name not in members:
                raise MirrorError(f"Archive is missing blob {blob.digest}")

    def _validate_backup_archive(self, archive: tarfile.TarFile) -> dict[str, tarfile.TarInfo]:
        members: dict[str, tarfile.TarInfo] = {}
        for member in archive.getmembers():
            name = member.name
            if name in {"", "."}:
                continue
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or "\\" in name:
                raise MirrorError(f"Unsafe path in backup archive: {name!r}")
            if path.parts[0] not in {"backup.json", "index.json", "manifests", "blobs"}:
                raise MirrorError(f"Unexpected file in backup archive: {name!r}")
            if not (member.isfile() or member.isdir()):
                raise MirrorError(f"Unsupported archive member type: {name!r}")
            if name in members:
                raise MirrorError(f"Duplicate file in backup archive: {name!r}")
            members[name] = member
        for required in ("backup.json", "index.json"):
            if required not in members:
                raise MirrorError(f"Backup archive is missing {required}")
        return members

    def _validate_archive_contents(
        self,
        members: dict[str, tarfile.TarInfo],
        index: MirrorIndex,
        files: list[BackupFile] | None = None,
        index_bytes: bytes | None = None,
    ) -> None:
        expected = {"backup.json", "index.json"}
        expected_files = {"index.json"}
        for entry in index.models.values():
            expected.add(entry.manifest_path)
            expected_files.add(entry.manifest_path)
            if entry.manifest_path not in members:
                raise MirrorError(f"Archive is missing manifest {entry.manifest_path}")
            for blob in entry.blobs:
                blob_path = f"blobs/{blob_filename(blob.digest)}"
                expected.add(blob_path)
                expected_files.add(blob_path)
                if blob_path not in members:
                    raise MirrorError(f"Archive is missing blob {blob.digest}")
        for name, member in members.items():
            if member.isdir():
                continue
            if name not in expected:
                raise MirrorError(f"Unexpected file in backup archive: {name!r}")
        if not files:
            return  # older backup format without an integrity inventory

        inventory = {item.path: item for item in files}
        if len(inventory) != len(files):
            raise MirrorError("Backup integrity inventory contains duplicate paths")
        if set(inventory) != expected_files:
            missing = sorted(expected_files - set(inventory))
            extra = sorted(set(inventory) - expected_files)
            raise MirrorError(
                f"Backup integrity inventory does not match its index (missing={missing}, extra={extra})"
            )
        index_entry = inventory["index.json"]
        if index_bytes is None or len(index_bytes) != index_entry.size:
            raise MirrorError("Backup index.json size does not match its metadata")
        if hashlib.sha256(index_bytes).hexdigest() != index_entry.sha256:
            raise MirrorError("Backup index.json checksum does not match its metadata")
        for entry in index.models.values():
            manifest_entry = inventory[entry.manifest_path]
            if manifest_entry.sha256 != entry.manifest_digest.removeprefix("sha256:"):
                raise MirrorError(f"Backup metadata hash mismatch for manifest {entry.manifest_path}")
            if members[entry.manifest_path].size != manifest_entry.size:
                raise MirrorError(f"Backup size mismatch for manifest {entry.manifest_path}")
            for blob in entry.blobs:
                blob_path = f"blobs/{blob_filename(blob.digest)}"
                blob_entry = inventory[blob_path]
                if blob_entry.sha256 != blob.digest.removeprefix("sha256:"):
                    raise MirrorError(f"Backup metadata hash mismatch for blob {blob.digest}")
                if blob_entry.size != blob.size or members[blob_path].size != blob.size:
                    raise MirrorError(f"Backup size mismatch for blob {blob.digest}")

    def _restore_entry(
        self,
        archive: tarfile.TarFile,
        members: dict[str, tarfile.TarInfo],
        entry: MirrorModel,
        progress: ProgressCallback | None,
    ) -> None:
        manifest_data = _read_tar_member(archive, members, entry.manifest_path)
        self._write_manifest(entry, manifest_data)
        for blob in entry.blobs:
            name = f"blobs/{blob_filename(blob.digest)}"
            source = archive.extractfile(members[name])
            if source is None:
                raise MirrorError(f"Cannot read {name} from archive")
            with source:
                self._copy_verified_stream(
                    source,
                    self.settings.blobs_dir / blob_filename(blob.digest),
                    blob.digest,
                    blob.size,
                    entry.display_name,
                    "restore",
                    progress,
                )

    def _write_manifest(self, entry: MirrorModel, data: bytes) -> None:
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        if digest != entry.manifest_digest:
            raise MirrorError(
                f"Manifest digest mismatch for {entry.display_name}: expected "
                f"{entry.manifest_digest}, got {digest}"
            )
        path = self._entry_manifest_path(entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = _temporary_path(path)
        temporary.write_bytes(data)
        os.replace(temporary, path)

    def _copy_verified_stream(
        self,
        source: IO[bytes],
        destination: Path,
        digest: str,
        size: int,
        model: str,
        kind: str,
        progress: ProgressCallback | None,
    ) -> None:
        if (
            destination.exists()
            and (not size or destination.stat().st_size == size)
            and "sha256:" + _sha256_file(destination) == digest
        ):
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = _temporary_path(destination)
        hasher = hashlib.sha256()
        completed = 0
        try:
            with temporary.open("wb") as handle:
                while True:
                    chunk = source.read(self.settings.download_chunk_size)
                    if not chunk:
                        break
                    handle.write(chunk)
                    hasher.update(chunk)
                    completed += len(chunk)
                    emit(
                        progress,
                        ProgressEvent(
                            kind=kind,
                            model=model,
                            digest=digest,
                            completed=completed,
                            total=size,
                            message=f"{kind} {model}",
                        ),
                    )
            if size and completed != size:
                raise MirrorError(f"Size mismatch for {digest}: expected {size} bytes, got {completed}")
            actual = "sha256:" + hasher.hexdigest()
            if actual != digest:
                raise MirrorError(f"Checksum mismatch for {digest}: content is {actual}")
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def _verify_entry(self, entry: MirrorModel, full: bool = True) -> VerificationResult:
        manifest_path = self._entry_manifest_path(entry)
        manifest_ok = manifest_path.is_file()
        if manifest_ok and full:
            manifest_ok = "sha256:" + _sha256_file(manifest_path) == entry.manifest_digest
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
            if full and "sha256:" + _sha256_file(path) != blob.digest:
                corrupt.append(blob.digest)
        return VerificationResult(
            key=entry.key,
            ok=manifest_ok and not missing and not corrupt,
            manifest_ok=manifest_ok,
            missing_blobs=missing,
            corrupt_blobs=corrupt,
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
        manifest_data = manifest_path.read_bytes()
        manifest_digest = "sha256:" + hashlib.sha256(manifest_data).hexdigest()
        if manifest_digest != entry.manifest_digest:
            raise MirrorError(f"Manifest for {entry.display_name} is corrupt; run 'mirror verify'")
        manifest = json.loads(manifest_data)
        layers = manifest.get("layers", [])

        for descriptor in [manifest.get("config"), *layers]:
            if not descriptor:
                continue
            digest = descriptor["digest"]
            path = self.settings.blobs_dir / blob_filename(digest)
            if not path.is_file():
                raise MirrorError(f"Blob {digest} for {entry.display_name} is missing from the mirror")
            expected_size = int(descriptor.get("size") or 0)
            if expected_size and path.stat().st_size != expected_size:
                raise MirrorError(f"Blob {digest} for {entry.display_name} has an unexpected size")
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


def _entry_reference(entry: MirrorModel) -> str:
    base = f"{entry.registry}/{entry.namespace}/{entry.name}:{entry.tag}"
    return f"{base}@{entry.digest}" if entry.digest else base


def _temporary_path(path: Path) -> Path:
    """Return a unique temporary path next to ``path``."""
    return path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")


def _tar_add_bytes(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = int(utcnow().timestamp())
    info.mode = 0o644
    archive.addfile(info, io.BytesIO(data))


def _read_tar_member(archive: tarfile.TarFile, members: dict[str, tarfile.TarInfo], name: str) -> bytes:
    member = members.get(name)
    if member is None:
        raise MirrorError(f"Backup archive is missing {name}")
    handle = archive.extractfile(member)
    if handle is None:
        raise MirrorError(f"Cannot read {name} from backup archive")
    with handle:
        return handle.read()


def _disk_usage(path: Path) -> Any | None:
    try:
        return shutil.disk_usage(path)
    except OSError:
        return None


def _path_within(path: Path, directory: Path) -> bool:
    try:
        path.expanduser().resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False
