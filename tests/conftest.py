from __future__ import annotations

from pathlib import Path

import pytest

from ollama_mirror.config import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    result = Settings(
        mirror_dir=tmp_path / "mirror",
        ollama_host="http://ollama.test",
        registry_url="https://registry.test",
        catalog_base_url="https://catalog.test",
        catalog_cache_ttl_seconds=3600,
        max_concurrent_downloads=2,
        download_retries=1,
    )
    result.ensure_directories()
    return result


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"