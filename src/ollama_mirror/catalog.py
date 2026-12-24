"""Scraper/cache for the public Ollama model library.

Ollama does not publish a stable JSON catalog for its open library, so the
catalog is built from the public library pages and cached under the mirror
directory.  Parsing is deliberately defensive: a page layout change should
degrade metadata quality, not break mirroring.  Exact sizes and digests always
come from the registry manifest when a model is mirrored.
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from .config import Settings
from .models import (
    CatalogModel,
    LocalModel,
    MirrorModel,
    ModelQuery,
    ModelTag,
    utcnow,
)

USER_AGENT = "Mozilla/5.0 (compatible; ollama-mirror/0.1; +https://ollama.com)"
KNOWN_CAPABILITIES = {
    "tools",
    "thinking",
    "vision",
    "embedding",
    "cloud",
    "code",
    "decision",
    "audio",
}
_PARAMETER_RE = re.compile(r"^(?:\d+(?:\.\d+)?b|\d+x\d+(?:\.\d+)?b|e\d+b)$", re.IGNORECASE)
_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(TB|GB|MB|KB)", re.IGNORECASE)
_RELATIVE_RE = re.compile(r"(\d+|an?)\s*(second|minute|hour|day|week|month|year)s?\s+ago", re.IGNORECASE)


class CatalogCache(BaseModel):
    fetched_at: datetime = Field(default_factory=utcnow)
    models: list[CatalogModel] = Field(default_factory=list)


class TagCache(BaseModel):
    fetched_at: datetime = Field(default_factory=utcnow)
    tags: list[ModelTag] = Field(default_factory=list)


def parse_compact_number(value: str) -> int | None:
    text = value.strip().replace(",", "")
    match = re.match(r"^(\d+(?:\.\d+)?)\s*([KMBT]?)$", text, re.IGNORECASE)
    if not match:
        return None
    number = float(match.group(1))
    suffix = match.group(2).upper()
    multiplier = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000, "T": 1_000_000_000_000}[suffix]
    return int(number * multiplier)


def parse_size_text(value: str) -> int | None:
    match = _SIZE_RE.search(value)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).upper()
    multiplier = {"KB": 1_000, "MB": 1_000_000, "GB": 1_000_000_000, "TB": 1_000_000_000_000}[unit]
    return int(number * multiplier)


def parse_relative_date(value: str, now: datetime | None = None) -> datetime | None:
    text = value.strip().lower()
    now = now or utcnow()
    if text in {"just now", "today"}:
        return now
    if text == "yesterday":
        return now - timedelta(days=1)
    match = _RELATIVE_RE.search(text)
    if not match:
        return None
    amount_text, unit = match.groups()
    amount = 1 if amount_text in {"a", "an"} else int(amount_text)
    deltas = {
        "second": timedelta(seconds=amount),
        "minute": timedelta(minutes=amount),
        "hour": timedelta(hours=amount),
        "day": timedelta(days=amount),
        "week": timedelta(weeks=amount),
        "month": timedelta(days=30 * amount),
        "year": timedelta(days=365 * amount),
    }
    return now - deltas[unit]


def parse_date_title(value: str) -> datetime | None:
    text = value.strip()
    if text.lower().startswith("updated "):
        text = text[8:].strip()
    for fmt in ("%b %d, %Y %I:%M %p UTC", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def parameter_size_to_bytes(value: str) -> int | None:
    match = re.match(r"^(\d+(?:\.\d+)?)b$", value, re.IGNORECASE)
    if not match:
        return None
    return int(float(match.group(1)) * 1_000_000_000)


def _tag_parts(tag: str) -> tuple[str | None, str | None]:
    parameter = None
    quantization = None
    match = re.search(r"(?:^|-)(e?\d+(?:\.\d+)?b)(?:-|$)", tag, re.IGNORECASE)
    if match:
        parameter = match.group(1)
    match = re.search(r"-(q\d+_[A-Za-z0-9_]+|fp16|bf16|f16|f32|int8|int4)$", tag, re.IGNORECASE)
    if match:
        quantization = match.group(1)
    return parameter, quantization


class OllamaCatalog:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # ------------------------------------------------------------------ models
    @property
    def cache_file(self) -> Path:
        return self.settings.cache_dir / "catalog.json"

    async def get_models(self, refresh: bool = False, sort: str = "popular") -> list[CatalogModel]:
        """Return the cached catalog, refreshing it when stale.

        If the network is unavailable, a stale cache is used rather than
        failing, so the TUI and mirror remain usable offline.
        """
        cached_models: list[CatalogModel] | None = None
        if self.cache_file.is_file():
            try:
                cache = CatalogCache.model_validate_json(self.cache_file.read_text(encoding="utf-8"))
                cached_models = cache.models
                age = (utcnow() - cache.fetched_at).total_seconds()
                if not refresh and age < self.settings.catalog_cache_ttl_seconds:
                    return self._attach_cached_tags(cache.models)
            except (OSError, ValueError):
                pass
        try:
            models = await self.fetch_models(sort=sort)
        except CatalogError:
            if cached_models is not None:
                return self._attach_cached_tags(cached_models)
            raise
        if not models:
            if cached_models is not None:
                return self._attach_cached_tags(cached_models)
            raise CatalogError("No models were parsed from the Ollama library")
        self.settings.ensure_directories()
        _atomic_write_text(self.cache_file, CatalogCache(models=models).model_dump_json(indent=2))
        return self._attach_cached_tags(models)

    async def fetch_models(self, query: str | None = None, sort: str = "popular") -> list[CatalogModel]:
        if query:
            url = f"{self.settings.catalog_base_url}/search?q={quote(query)}"
        else:
            url = f"{self.settings.catalog_base_url}/library?sort={quote(sort)}"
        html = await self._fetch_text(url)
        return self.parse_library(html)

    async def _fetch_text(self, url: str) -> str:
        timeout = httpx.Timeout(self.settings.request_timeout_seconds)
        async with httpx.AsyncClient(
            follow_redirects=True, timeout=timeout, headers={"User-Agent": USER_AGENT}
        ) as client:
            try:
                response = await client.get(url)
                response.raise_for_status()
                return response.text
            except httpx.HTTPError as exc:
                raise CatalogError(f"Failed to fetch {url}: {exc}") from exc

    def parse_library(self, html: str) -> list[CatalogModel]:
        soup = BeautifulSoup(html, "html.parser")
        models: list[CatalogModel] = []
        seen: set[str] = set()
        for anchor in soup.select('a[href^="/library/"]'):
            href = str(anchor.get("href", ""))
            name = href.removeprefix("/library/").split("?", 1)[0].strip("/")
            if not name or ":" in name or name in seen:
                continue
            heading = anchor.find("h2")
            if heading is None:
                continue
            seen.add(name)
            description = ""
            paragraph = anchor.find("p")
            if paragraph is not None:
                description = paragraph.get_text(" ", strip=True)

            capabilities: list[str] = []
            parameter_sizes: list[str] = []
            for span in anchor.find_all("span"):
                text = span.get_text(" ", strip=True)
                lowered = text.lower()
                if lowered in KNOWN_CAPABILITIES and lowered not in capabilities:
                    capabilities.append(lowered)
                if _PARAMETER_RE.match(text) and lowered not in parameter_sizes:
                    parameter_sizes.append(lowered)

            pulls = self._parse_pulls(anchor)
            tags_count = self._parse_tags_count(anchor)
            updated_at, updated_text = self._parse_updated(anchor)
            models.append(
                CatalogModel(
                    name=name,
                    description=description,
                    capabilities=capabilities,
                    parameter_sizes=parameter_sizes,
                    pulls=pulls,
                    tags_count=tags_count,
                    updated_at=updated_at,
                    updated_text=updated_text,
                    url=f"{self.settings.catalog_base_url}/library/{name}",
                    is_cloud="cloud" in capabilities,
                )
            )
        return models

    @staticmethod
    def _parse_pulls(anchor: object) -> int | None:
        for span in anchor.find_all("span"):  # type: ignore[attr-defined]
            title = span.get("title")
            if title and "download" in title.lower():
                match = re.search(r"([\d,]+)", title)
                if match:
                    return parse_compact_number(match.group(1))
            if span.get_text(strip=True) == "Pulls":
                parent = span.parent
                if parent is not None:
                    values = parent.find_all("span")
                    if values:
                        return parse_compact_number(values[0].get_text(strip=True))
        return None

    @staticmethod
    def _parse_tags_count(anchor: object) -> int | None:
        for span in anchor.find_all("span"):  # type: ignore[attr-defined]
            text = span.get_text(" ", strip=True)
            if text == "Tags":
                parent = span.parent
                if parent is not None:
                    values = parent.find_all("span")
                    if values:
                        return parse_compact_number(values[0].get_text(strip=True))
            match = re.match(r"^(\d+)\s+tags$", text, re.IGNORECASE)
            if match:
                return int(match.group(1))
        return None

    @staticmethod
    def _parse_updated(anchor: object) -> tuple[datetime | None, str | None]:
        for span in anchor.find_all("span"):  # type: ignore[attr-defined]
            title = span.get("title")
            if not title:
                continue
            parsed = parse_date_title(title)
            if parsed is not None:
                return parsed, span.get_text(" ", strip=True)
        return None, None

    def _attach_cached_tags(self, models: list[CatalogModel]) -> list[CatalogModel]:
        for model in models:
            path = self._tags_cache_file(model.name)
            if path.is_file():
                try:
                    cache = TagCache.model_validate_json(path.read_text(encoding="utf-8"))
                    model.tags = cache.tags
                except (OSError, ValueError):
                    continue
        return models

    # -------------------------------------------------------------------- tags
    def _tags_cache_file(self, name: str) -> Path:
        safe = name.replace("/", "__")
        return self.settings.tags_cache_dir / f"{safe}.json"

    async def get_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        cache_file = self._tags_cache_file(name)
        cached_tags: list[ModelTag] | None = None
        if cache_file.is_file():
            try:
                cache = TagCache.model_validate_json(cache_file.read_text(encoding="utf-8"))
                cached_tags = cache.tags
                age = (utcnow() - cache.fetched_at).total_seconds()
                if not refresh and age < self.settings.catalog_cache_ttl_seconds:
                    return cache.tags
            except (OSError, ValueError):
                pass
        url = f"{self.settings.catalog_base_url}/library/{quote(name)}/tags"
        try:
            html = await self._fetch_text(url)
        except CatalogError:
            if cached_tags is not None:
                return cached_tags
            raise
        tags = self.parse_tags(name, html)
        if not tags and cached_tags is not None:
            return cached_tags
        self.settings.ensure_directories()
        _atomic_write_text(cache_file, TagCache(tags=tags).model_dump_json(indent=2))
        return tags

    def parse_tags(self, name: str, html: str) -> list[ModelTag]:
        soup = BeautifulSoup(html, "html.parser")
        tags: list[ModelTag] = []
        seen: set[str] = set()
        prefix = f"/library/{name}:"
        for anchor in soup.select('a[href^="/library/"]'):
            href = str(anchor.get("href", ""))
            if not href.startswith(prefix):
                continue
            tag_name = href.removeprefix("/library/").split("?", 1)[0]
            if tag_name in seen or not tag_name.startswith(f"{name}:"):
                continue
            seen.add(tag_name)
            tag = tag_name.split(":", 1)[1]
            container = anchor.find_parent(
                "div", class_=lambda value: value and "px-4" in value and "py-3" in value
            )
            text = (
                container.get_text(" ", strip=True)
                if container is not None
                else anchor.get_text(" ", strip=True)
            )
            size_match = _SIZE_RE.search(text)
            size_display = size_match.group(0) if size_match else None
            context_match = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)([KMG])(?![A-Za-z])", text)
            context_display = context_match.group(0) if context_match else None
            context_length = None
            if context_match:
                context_length = int(
                    float(context_match.group(1))
                    * {"K": 1_000, "M": 1_000_000, "G": 1_000_000_000}[context_match.group(2)]
                )
            digest = None
            mono = container.select_one("span.font-mono") if container is not None else None
            if mono is not None:
                candidate = mono.get_text(strip=True)
                if re.match(r"^[0-9a-f]{12,64}$", candidate):
                    digest = candidate
            updated_text = None
            relative = _RELATIVE_RE.search(text)
            if relative:
                updated_text = relative.group(0)
            elif "yesterday" in text.lower():
                updated_text = "yesterday"
            elif "today" in text.lower():
                updated_text = "today"
            parameter_size, quantization = _tag_parts(tag)
            input_types = []
            if "text input" in text.lower():
                input_types.append("text")
            if "image input" in text.lower():
                input_types.append("image")
            if "audio input" in text.lower():
                input_types.append("audio")
            tags.append(
                ModelTag(
                    name=tag_name,
                    model=name,
                    tag=tag,
                    digest=digest,
                    size_bytes=parse_size_text(size_display) if size_display else None,
                    size_display=size_display,
                    parameter_size=parameter_size,
                    quantization=quantization,
                    context_length=context_length,
                    context_display=context_display,
                    input_types=input_types,
                    updated_at=parse_relative_date(updated_text) if updated_text else None,
                    updated_text=updated_text,
                )
            )
        return tags

    # --------------------------------------------------------------- filtering
    def filter_models(
        self,
        models: list[CatalogModel],
        query: ModelQuery,
        mirrored: list[MirrorModel] | None = None,
        local: list[LocalModel] | None = None,
    ) -> list[CatalogModel]:
        mirrored_names = {item.name for item in (mirrored or []) if item.namespace == "library"}
        local_names = {item.name.split(":", 1)[0] for item in (local or [])}

        filtered: list[CatalogModel] = []
        text = query.text.casefold() if query.text else None
        for model in models:
            if text and text not in model.name.casefold() and text not in model.description.casefold():
                continue
            if query.capabilities and not all(
                capability.lower() in {item.lower() for item in model.capabilities}
                for capability in query.capabilities
            ):
                continue
            if query.only_mirrored and model.name not in mirrored_names:
                continue
            if query.only_local and model.name not in local_names:
                continue
            if query.updated_after and (model.updated_at is None or model.updated_at < query.updated_after):
                continue
            if query.updated_before and (model.updated_at is None or model.updated_at > query.updated_before):
                continue
            candidate_tags = model.tags
            if not query.include_cloud and model.tags:
                candidate_tags = [tag for tag in model.tags if not tag.is_cloud]
                if not candidate_tags:
                    continue
            if query.min_size_bytes is not None or query.max_size_bytes is not None:
                low = query.min_size_bytes if query.min_size_bytes is not None else 0
                high = query.max_size_bytes if query.max_size_bytes is not None else (1 << 62)
                sizes = [tag.size_bytes for tag in candidate_tags if tag.size_bytes]
                if not sizes:
                    # Fall back to the parameter sizes shown on the library
                    # card.  Unknown sizes cannot satisfy a size filter;
                    # fetch tags (or mirror the model) for exact metadata.
                    sizes = [
                        estimate
                        for estimate in (parameter_size_to_bytes(value) for value in model.parameter_sizes)
                        if estimate is not None
                    ]
                if not any(low <= size <= high for size in sizes):
                    continue
            filtered.append(model)

        reverse = query.descending
        if query.sort_by == "updated":
            filtered.sort(
                key=lambda item: item.updated_at or datetime.min.replace(tzinfo=UTC), reverse=reverse
            )
        elif query.sort_by == "size":
            filtered.sort(key=lambda item: item.size_bytes or 0, reverse=reverse)
        elif query.sort_by == "pulls":
            filtered.sort(key=lambda item: item.pulls or 0, reverse=reverse)
        else:
            filtered.sort(key=lambda item: item.name.casefold(), reverse=reverse)

        if query.offset:
            filtered = filtered[query.offset :]
        if query.limit is not None:
            filtered = filtered[: query.limit]
        return filtered


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


class CatalogError(RuntimeError):
    """Raised when the Ollama library cannot be fetched."""
