"""Application service layer.

The TUI, HTTP API and future MCP server all call this module.  Keeping the
business logic here prevents the three front-ends from drifting apart.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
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
    OllamaDeployment,
    OllamaDeploymentInventory,
    OllamaDeploymentStatus,
    OllamaOperationResult,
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

    # ------------------------------------------------------------- deployments
    def ollama_deployments(self) -> list[OllamaDeployment]:
        """Return the default daemon followed by all named deployments."""
        return [
            OllamaDeployment(
                name="default", host=self.settings.ollama_host, is_default=True
            ),
            *[
                OllamaDeployment(name=name, host=host)
                for name, host in self.settings.ollama_deployments.items()
            ],
        ]

    def resolve_ollama_targets(self, targets: list[str] | None = None) -> list[str]:
        """Resolve operation targets, defaulting to the original local daemon."""
        available = {deployment.name for deployment in self.ollama_deployments()}
        names = list(dict.fromkeys(targets or ["default"]))
        unknown = sorted(set(names) - available)
        if unknown:
            raise ValueError(
                f"Unknown Ollama deployment(s): {', '.join(unknown)}. "
                f"Available: {', '.join(sorted(available))}"
            )
        return names

    def ollama_host_for(self, target: str | None = None) -> str:
        name = self.resolve_ollama_targets([target] if target else None)[0]
        return next(
            deployment.host
            for deployment in self.ollama_deployments()
            if deployment.name == name
        )

    def _ollama_client(self, target: str | None = None) -> OllamaClient:
        host = self.ollama_host_for(target)
        return OllamaClient(self.settings.model_copy(update={"ollama_host": host}))

    @staticmethod
    def _target_progress(
        progress: ProgressCallback | None, target: str
    ) -> ProgressCallback | None:
        if progress is None:
            return None

        def callback(event: ProgressEvent) -> None:
            message = f"[{target}] {event.message}" if event.message else event.message
            progress(event.model_copy(update={"target": target, "message": message}))

        return callback

    async def deployment_inventories(
        self, targets: list[str] | None = None
    ) -> list[OllamaDeploymentInventory]:
        """Fetch daemon models concurrently without failing the other targets."""
        deployments = self.ollama_deployments()
        if targets:
            selected = set(self.resolve_ollama_targets(targets))
            deployments = [item for item in deployments if item.name in selected]

        async def check(deployment: OllamaDeployment) -> OllamaDeploymentInventory:
            try:
                async with self._ollama_client(deployment.name) as client:
                    version = await client.version()
                    models = await client.list_models()
                return OllamaDeploymentInventory(
                    **deployment.model_dump(),
                    available=True,
                    version=version,
                    model_count=len(models),
                    models=models,
                )
            except (OllamaError, OSError, ValueError) as exc:
                return OllamaDeploymentInventory(
                    **deployment.model_dump(), available=False, error=str(exc)
                )

        return list(await asyncio.gather(*(check(item) for item in deployments)))

    async def deployment_statuses(
        self, targets: list[str] | None = None
    ) -> list[OllamaDeploymentStatus]:
        """Check configured deployments concurrently without failing the others."""
        inventories = await self.deployment_inventories(targets)
        return [
            OllamaDeploymentStatus(**item.model_dump(exclude={"models"}))
            for item in inventories
        ]

    # ------------------------------------------------------------------ status
    async def status(self) -> dict[str, Any]:
        statuses, stats = await asyncio.gather(
            self.deployment_statuses(), asyncio.to_thread(self.store.stats)
        )
        default = next(item for item in statuses if item.is_default)
        daemon: dict[str, Any] = {
            "available": default.available,
            "host": default.host,
            "models": default.model_count,
        }
        if default.version is not None:
            daemon["version"] = default.version
        if default.error is not None:
            daemon["error"] = default.error
        return {
            "daemon": daemon,
            "deployments": [item.model_dump(mode="json") for item in statuses],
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
        with suppress(OllamaError, OSError, ValueError):
            local = await self.daemon_models()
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
        targets: list[str] | None = None,
    ) -> list[OllamaOperationResult]:
        """Import mirrored models into one or more independent Ollama targets.

        A missing model or an unreachable daemon produces a failed result for
        that target/model; it does not stop imports to the other deployments.
        """
        store = self.store
        if source_mirror is not None:
            source_dir = source_mirror.expanduser().resolve()
            if not (source_dir / "mirror-index.json").is_file():
                raise MirrorError(f"{source_dir} is not an ollama-mirror directory")
            source_settings = self.settings.model_copy(update={"mirror_dir": source_dir})
            store = MirrorStore(source_settings)
        target_names = self.resolve_ollama_targets(targets)
        results: list[OllamaOperationResult] = []
        for target in target_names:
            target_progress = self._target_progress(progress, target)
            try:
                async with self._ollama_client(target) as client:
                    for ref in refs:
                        try:
                            outcome = await store.import_model(
                                ref, client, progress=target_progress, force=force
                            )
                        except (MirrorError, OllamaError, OSError, ValueError) as exc:
                            results.append(
                                OllamaOperationResult(
                                    target=target,
                                    model=ref.display_name,
                                    status="failed",
                                    error=str(exc),
                                )
                            )
                        else:
                            results.append(
                                OllamaOperationResult(
                                    target=target,
                                    model=ref.display_name,
                                    status=outcome["status"],
                                )
                            )
            except (OllamaError, OSError, ValueError) as exc:
                completed = {item.model for item in results if item.target == target}
                for ref in refs:
                    if ref.display_name not in completed:
                        results.append(
                            OllamaOperationResult(
                                target=target,
                                model=ref.display_name,
                                status="failed",
                                error=str(exc),
                            )
                        )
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
    async def daemon_models(self, target: str | None = None) -> list[LocalModel]:
        async with self._ollama_client(target) as client:
            return await client.list_models()

    async def daemon_pull(
        self,
        names: list[str],
        progress: ProgressCallback | None = None,
        targets: list[str] | None = None,
    ) -> list[OllamaOperationResult]:
        """Ask selected daemons to pull models, isolating target failures."""
        results: list[OllamaOperationResult] = []
        for target in self.resolve_ollama_targets(targets):
            target_progress = self._target_progress(progress, target)
            try:
                async with self._ollama_client(target) as client:
                    for name in names:
                        try:
                            await client.pull(name, target_progress)
                        except (OllamaError, OSError, ValueError) as exc:
                            results.append(
                                OllamaOperationResult(
                                    target=target,
                                    model=name,
                                    status="failed",
                                    error=str(exc),
                                )
                            )
                        else:
                            results.append(
                                OllamaOperationResult(
                                    target=target, model=name, status="pulled"
                                )
                            )
            except (OllamaError, OSError, ValueError) as exc:
                completed = {item.model for item in results if item.target == target}
                for name in names:
                    if name not in completed:
                        results.append(
                            OllamaOperationResult(
                                target=target,
                                model=name,
                                status="failed",
                                error=str(exc),
                            )
                        )
        return results


def parse_refs(values: list[str], settings: Settings | None = None) -> list[ModelRef]:
    host = "registry.ollama.ai"
    if settings is not None:
        from urllib.parse import urlparse

        parsed = urlparse(settings.registry_url)
        if parsed.netloc:
            host = parsed.netloc
    return [parse_model_ref(value, default_host=host) for value in values]