"""Application service layer.

The TUI, HTTP API and future MCP server all call this module.  Keeping the
business logic here prevents the three front-ends from drifting apart.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from .catalog import OllamaCatalog
from .config import Settings
from .mirror import MirrorError, MirrorStore
from .models import (
    CatalogModel,
    LocalModel,
    MirrorModel,
    MirrorStats,
    ModelQuery,
    ModelTag,
    ProgressEvent,
    TransferResult,
    VerificationResult,
)
from .ollama import OllamaClient, OllamaError
from .progress import ProgressCallback, emit
from .references import ModelRef, parse_model_ref
from .registry import RegistryClient


class MirrorService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = MirrorStore(settings)
        self.catalog = OllamaCatalog(settings)

    # ------------------------------------------------------------------ status
    async def status(self) -> dict[str, Any]:
        daemon: dict[str, Any] = {"available": False, "host": self.settings.ollama_host}
        try:
            async with OllamaClient(self.settings) as client:
                daemon["version"] = await client.version()
                daemon["available"] = True
                daemon["models"] = len(await client.list_models())
        except (OllamaError, OSError, ValueError) as exc:
            daemon["error"] = str(exc)
        stats = await asyncio.to_thread(self.store.stats)
        return {
            "daemon": daemon,
            "mirror": stats.model_dump(),
            "registry": self.settings.registry_url,
            "catalog": self.settings.catalog_base_url,
        }

    # ----------------------------------------------------------------- catalog
    async def catalog_models(
        self,
        query: ModelQuery | None = None,
        refresh: bool = False,
        sort: str = "popular",
    ) -> list[CatalogModel]:
        models = await self.catalog.get_models(refresh=refresh, sort=sort)
        local: list[LocalModel] = []
        try:
            async with OllamaClient(self.settings) as client:
                local = await client.list_models()
        except (OllamaError, OSError, ValueError):
            pass
        mirrored = await asyncio.to_thread(self.store.list_models)
        return self.catalog.filter_models(models, query or ModelQuery(), mirrored, local)

    async def catalog_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        return await self.catalog.get_tags(name, refresh=refresh)

    # ------------------------------------------------------------------- mirror
    async def mirror_models(self) -> list[MirrorModel]:
        return await asyncio.to_thread(self.store.list_models)

    async def mirror_stats(self) -> MirrorStats:
        return await asyncio.to_thread(self.store.stats)

    async def pull_to_mirror(
        self,
        refs: list[ModelRef],
        progress: ProgressCallback | None = None,
        force: bool = False,
    ) -> list[MirrorModel]:
        results: list[MirrorModel] = []
        async with RegistryClient(self.settings) as registry:
            for index, ref in enumerate(refs, start=1):
                emit(
                    progress,
                    ProgressEvent(
                        kind="status",
                        model=ref.display_name,
                        completed=index - 1,
                        total=len(refs),
                        message=f"mirroring {ref.display_name} ({index}/{len(refs)})",
                    ),
                )
                results.append(await self.store.pull(ref, registry, progress=progress, force=force))
        return results

    async def import_to_ollama(
        self,
        refs: list[ModelRef],
        progress: ProgressCallback | None = None,
        force: bool = False,
        source_mirror: Path | None = None,
    ) -> list[dict[str, Any]]:
        store = self.store
        if source_mirror is not None:
            source_dir = source_mirror.expanduser().resolve()
            if not (source_dir / "mirror-index.json").is_file():
                raise MirrorError(f"{source_dir} is not an ollama-mirror directory")
            source_settings = self.settings.model_copy(update={"mirror_dir": source_dir})
            store = MirrorStore(source_settings)
        results: list[dict[str, Any]] = []
        async with OllamaClient(self.settings) as client:
            for ref in refs:
                results.append(await store.import_model(ref, client, progress=progress, force=force))
        return results

    async def verify_mirror(
        self,
        refs: list[ModelRef] | None = None,
        full: bool = True,
        progress: ProgressCallback | None = None,
    ) -> list[VerificationResult]:
        if refs:
            results: list[VerificationResult] = []
            for ref in refs:
                results.extend(
                    await asyncio.to_thread(self.store.verify, ref, full, progress)
                )
            return results
        return await asyncio.to_thread(self.store.verify, None, full, progress)

    async def backup_mirror(
        self,
        output: Path,
        refs: list[ModelRef] | None = None,
        force: bool = False,
        verify: bool = False,
        progress: ProgressCallback | None = None,
    ) -> Path:
        return await asyncio.to_thread(
            self.store.backup, output, refs, force, verify, progress
        )

    async def restore_mirror(
        self,
        archive: Path,
        refs: list[ModelRef] | None = None,
        force: bool = False,
        progress: ProgressCallback | None = None,
    ) -> list[TransferResult]:
        return await asyncio.to_thread(
            self.store.restore, archive, refs, force, progress
        )

    async def copy_from_mirror(
        self,
        source_dir: Path,
        refs: list[ModelRef] | None = None,
        force: bool = False,
        progress: ProgressCallback | None = None,
    ) -> list[TransferResult]:
        return await asyncio.to_thread(
            self.store.copy_from, source_dir, refs, force, progress
        )

    async def remove_from_mirror(self, refs: list[ModelRef], gc: bool = True) -> list[str]:
        removed: list[str] = []
        for ref in refs:
            if await asyncio.to_thread(self.store.remove, ref, gc):
                removed.append(ref.display_name)
        return removed

    # ------------------------------------------------------------------- daemon
    async def daemon_models(self) -> list[LocalModel]:
        async with OllamaClient(self.settings) as client:
            return await client.list_models()

    async def daemon_pull(
        self, names: list[str], progress: ProgressCallback | None = None
    ) -> None:
        async with OllamaClient(self.settings) as client:
            for name in names:
                await client.pull(name, progress)


def parse_refs(values: list[str], settings: Settings | None = None) -> list[ModelRef]:
    host = "registry.ollama.ai"
    if settings is not None:
        from urllib.parse import urlparse

        parsed = urlparse(settings.registry_url)
        if parsed.netloc:
            host = parsed.netloc
    return [parse_model_ref(value, default_host=host) for value in values]