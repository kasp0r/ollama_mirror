"""Build the merged catalog/mirror/deployment tree used by the WebUI."""

from __future__ import annotations

import asyncio
from collections import defaultdict

from ..catalog import CatalogError
from ..models import (
    CatalogModel,
    LocalModel,
    MirrorModel,
    MirrorStats,
    OllamaDeploymentInventory,
    OllamaDeploymentStatus,
    utcnow,
)
from ..service import MirrorService
from .schemas import WebUIModel, WebUITag, WebUITreeResponse


def _mirror_family(entry: MirrorModel) -> str:
    if entry.namespace == "library":
        return entry.name
    return f"{entry.namespace}/{entry.name}"


def _local_family_tag(model: LocalModel) -> tuple[str, str]:
    base, separator, tag = model.name.rpartition(":")
    if not separator:
        base, tag = model.name, "latest"
    return base.removeprefix("library/"), tag


async def build_webui_tree(service: MirrorService, refresh: bool = False) -> WebUITreeResponse:
    warnings: list[str] = []

    async def catalog_models() -> list[CatalogModel]:
        try:
            return await service.catalog.get_models(refresh=refresh)
        except (CatalogError, OSError, ValueError) as exc:
            warnings.append(f"Online catalog unavailable: {exc}")
            return []

    # Independent lookups run concurrently; each daemon inventory is also
    # checked concurrently by MirrorService itself.
    catalog, mirrored, inventories, stats = await asyncio.gather(
        catalog_models(),
        service.mirror_models(),
        service.deployment_inventories(),
        service.mirror_stats(),
    )
    return merge_webui_tree(
        catalog=catalog,
        mirrored=mirrored,
        inventories=inventories,
        stats=stats,
        warnings=warnings,
    )


def merge_webui_tree(
    *,
    catalog: list[CatalogModel],
    mirrored: list[MirrorModel],
    inventories: list[OllamaDeploymentInventory],
    stats: MirrorStats,
    warnings: list[str],
) -> WebUITreeResponse:
    catalog_by_name = {model.name: model for model in catalog}
    mirror_by_family: dict[str, dict[str, MirrorModel]] = defaultdict(dict)
    for entry in mirrored:
        mirror_by_family[_mirror_family(entry)][entry.tag] = entry

    local_by_target: dict[str, dict[str, set[str]]] = {}
    deployment_statuses: list[OllamaDeploymentStatus] = []
    for inventory in inventories:
        by_family: dict[str, set[str]] = defaultdict(set)
        for local in inventory.models:
            family, tag = _local_family_tag(local)
            by_family[family].add(tag)
        local_by_target[inventory.name] = by_family
        deployment_statuses.append(OllamaDeploymentStatus(**inventory.model_dump(exclude={"models"})))
        if inventory.error:
            warnings.append(f"{inventory.name}: {inventory.error}")

    target_names = [item.name for item in inventories]
    family_names = (
        set(catalog_by_name)
        | set(mirror_by_family)
        | {family for by_family in local_by_target.values() for family in by_family}
    )
    models: list[WebUIModel] = []
    for family in family_names:
        catalog_model = catalog_by_name.get(family)
        mirror_tags = mirror_by_family.get(family, {})
        tag_names = set(mirror_tags)
        if catalog_model:
            tag_names.update(tag.tag for tag in catalog_model.tags)
        for by_family in local_by_target.values():
            tag_names.update(by_family.get(family, set()))

        catalog_tags = {tag.tag: tag for tag in catalog_model.tags} if catalog_model else {}
        tags: list[WebUITag] = []
        for short_tag in tag_names:
            mirror_entry = mirror_tags.get(short_tag)
            online_tag = catalog_tags.get(short_tag)
            deployments = {
                target: short_tag in local_by_target[target].get(family, set()) for target in target_names
            }
            size_bytes = (
                mirror_entry.size_bytes
                if mirror_entry is not None
                else online_tag.size_bytes
                if online_tag
                else None
            )
            size_display = (
                None if mirror_entry is not None else online_tag.size_display if online_tag else None
            )
            tags.append(
                WebUITag(
                    name=f"{family}:{short_tag}",
                    tag=short_tag,
                    online=online_tag is not None,
                    mirrored=mirror_entry is not None,
                    deployments=deployments,
                    size_bytes=size_bytes or None,
                    size_display=size_display,
                    context_display=online_tag.context_display if online_tag else None,
                    quantization=online_tag.quantization if online_tag else None,
                    updated_text=online_tag.updated_text if online_tag else None,
                )
            )
        tags.sort(
            key=lambda tag: (
                not tag.mirrored,
                not any(tag.deployments.values()),
                tag.tag.casefold(),
            )
        )
        models.append(
            WebUIModel(
                name=family,
                description=catalog_model.description if catalog_model else "",
                capabilities=catalog_model.capabilities if catalog_model else [],
                online=catalog_model is not None,
                tags_loaded=bool(catalog_model and catalog_model.tags),
                tags=tags,
            )
        )

    models.sort(
        key=lambda model: (
            not any(tag.mirrored for tag in model.tags),
            not any(any(tag.deployments.values()) for tag in model.tags),
            model.name.casefold(),
        )
    )
    return WebUITreeResponse(
        generated_at=utcnow(),
        models=models,
        deployments=deployment_statuses,
        stats=stats,
        warnings=warnings,
    )
