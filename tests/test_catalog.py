from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from ollama_mirror.catalog import (
    CatalogCache,
    OllamaCatalog,
    parse_compact_number,
    parse_relative_date,
    parse_size_text,
)
from ollama_mirror.config import Settings
from ollama_mirror.models import (
    CatalogModel,
    ModelQuery,
    ModelTag,
    is_cloud_tag_name,
    utcnow,
)


def test_parse_library(settings: Settings, fixtures_dir) -> None:
    html = (fixtures_dir / "library.html").read_text()
    models = OllamaCatalog(settings).parse_library(html)
    assert [model.name for model in models] == ["qwen3", "nomic-embed-text", "some-cloud"]
    qwen = models[0]
    assert qwen.description.startswith("Qwen3")
    assert qwen.capabilities == ["tools", "thinking"]
    assert qwen.parameter_sizes == ["0.6b", "4b", "30b"]
    assert qwen.pulls == 48_400_000
    assert qwen.tags_count == 58
    assert qwen.updated_at == datetime(2026, 12, 19, 8, 4, tzinfo=UTC)
    assert models[1].capabilities == ["embedding"]
    assert models[2].is_cloud is True


def test_parse_tags(settings: Settings, fixtures_dir) -> None:
    html = (fixtures_dir / "tags.html").read_text()
    tags = OllamaCatalog(settings).parse_tags("qwen3", html)
    assert [tag.name for tag in tags] == ["qwen3:4b", "qwen3:8b-q4_K_M"]
    assert tags[0].size_bytes == 2_500_000_000
    assert tags[0].context_length == 256_000
    assert tags[0].digest == "359d7dd4bcda"
    assert tags[0].parameter_size == "4b"
    assert tags[1].quantization == "q4_K_M"
    assert tags[1].context_length == 40_000
    assert tags[1].input_types == ["text"]


def test_filter_models(settings: Settings, fixtures_dir) -> None:
    models = OllamaCatalog(settings).parse_library((fixtures_dir / "library.html").read_text())
    models[0].tags = [
        ModelTag(name="qwen3:4b", model="qwen3", tag="4b", size_bytes=2_500_000_000),
        ModelTag(name="qwen3:30b", model="qwen3", tag="30b", size_bytes=19_000_000_000),
    ]
    catalog = OllamaCatalog(settings)
    assert [m.name for m in catalog.filter_models(models, ModelQuery(text="embed"))] == ["nomic-embed-text"]
    assert [m.name for m in catalog.filter_models(models, ModelQuery(capabilities=["embedding"]))] == [
        "nomic-embed-text"
    ]
    # Size filters use exact tag sizes when available, then parameter-size
    # estimates; models with unknown size are excluded.
    assert [m.name for m in catalog.filter_models(models, ModelQuery(max_size_bytes=3_000_000_000))] == [
        "qwen3"
    ]
    assert [m.name for m in catalog.filter_models(models, ModelQuery(min_size_bytes=6_000_000_000))] == [
        "qwen3"
    ]
    assert catalog.filter_models(models, ModelQuery(min_size_bytes=20_000_000_000)) == []
    assert catalog.filter_models(models, ModelQuery(max_size_bytes=0)) == []
    recent = catalog.filter_models(models, ModelQuery(updated_after=datetime(2026, 1, 1, tzinfo=UTC)))
    assert [m.name for m in recent] == ["qwen3", "some-cloud"]


def test_size_and_date_helpers() -> None:
    assert parse_compact_number("48.4M") == 48_400_000
    assert parse_compact_number("2,622") == 2_622
    assert parse_size_text("5.2GB") == 5_200_000_000
    assert parse_size_text("523MB") == 523_000_000
    now = datetime(2026, 12, 20, tzinfo=UTC)
    assert parse_relative_date("1 year ago", now) == datetime(2025, 12, 20, tzinfo=UTC)
    assert parse_relative_date("yesterday", now) == datetime(2026, 12, 19, tzinfo=UTC)


@respx.mock
@pytest.mark.asyncio
async def test_stale_catalog_cache_is_used_offline(settings) -> None:
    settings.ensure_directories()
    stale = CatalogModel(name="cached-model", description="from cache")
    OllamaCatalog(settings).cache_file.write_text(
        CatalogCache(
            models=[stale],
            fetched_at=utcnow() - timedelta(days=30),
        ).model_dump_json()
    )
    respx.get("https://catalog.test/library?sort=popular").mock(side_effect=httpx.ConnectError("offline"))
    models = await OllamaCatalog(settings).get_models()
    assert [model.name for model in models] == ["cached-model"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("cloud", True),
        ("20b-cloud", True),
        ("qwen3:cloud", True),
        ("qwen3:CLOUD", True),
        ("qwen3:4b", False),
        ("cloudy", False),
        ("qwen3:4b-cloud-extra", False),
    ],
)
def test_is_cloud_tag_name(value: str, expected: bool) -> None:
    assert is_cloud_tag_name(value) is expected


def test_cloud_only_models_are_filtered_by_default(settings: Settings) -> None:
    models = [
        CatalogModel(
            name="mixed",
            tags=[
                ModelTag(name="mixed:4b", model="mixed", tag="4b", size_bytes=4_000_000_000),
                ModelTag(name="mixed:cloud", model="mixed", tag="cloud"),
            ],
        ),
        CatalogModel(
            name="cloud-only",
            tags=[ModelTag(name="cloud-only:cloud", model="cloud-only", tag="cloud")],
        ),
        CatalogModel(name="no-tags-yet"),
    ]
    catalog = OllamaCatalog(settings)
    assert [m.name for m in catalog.filter_models(models, ModelQuery())] == [
        "mixed",
        "no-tags-yet",
    ]
    assert {m.name for m in catalog.filter_models(models, ModelQuery(include_cloud=True))} == {
        "cloud-only",
        "mixed",
        "no-tags-yet",
    }


def test_real_library_page_excerpt(settings: Settings, fixtures_dir) -> None:
    html = (fixtures_dir / "library_popular_excerpt.html").read_text(encoding="utf-8")
    models = {model.name: model for model in OllamaCatalog(settings).parse_library(html)}
    assert set(models) == {"llama3.1", "nomic-embed-text", "qwen3"}
    assert models["llama3.1"].pulls == 122100000
    assert models["llama3.1"].parameter_sizes == ["8b", "70b", "405b"]
    assert models["llama3.1"].capabilities == ["tools"]
    assert models["nomic-embed-text"].capabilities == ["embedding"]
    assert models["qwen3"].tags_count is not None


def test_real_tag_page_excerpt(settings: Settings, fixtures_dir) -> None:
    html = (fixtures_dir / "smollm2_tags_excerpt.html").read_text(encoding="utf-8")
    tags = {tag.tag: tag for tag in OllamaCatalog(settings).parse_tags("smollm2", html)}
    assert set(tags) == {"latest", "135m", "360m"}
    assert tags["135m"].digest == "9077fe9d2ae1"
    assert tags["135m"].size_bytes == 271000000
    assert tags["135m"].size_display == "271MB"
    assert tags["135m"].context_length == 8000
    assert tags["135m"].input_types == ["text"]
