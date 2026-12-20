"""Application configuration.

All settings can be overridden with environment variables prefixed with
``OLLAMA_MIRROR_`` (for example ``OLLAMA_MIRROR_MIRROR_DIR``) or with a
local ``.env`` file.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_MIRROR_DIR = Path("/mnt/8tb/backups/ollama_mirror")


class Settings(BaseSettings):
    """Runtime settings for the mirror, daemon, catalog and API."""

    model_config = SettingsConfigDict(
        env_prefix="OLLAMA_MIRROR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    mirror_dir: Path = Field(default=DEFAULT_MIRROR_DIR)
    ollama_host: str = "http://127.0.0.1:11434"
    registry_url: str = "https://registry.ollama.ai"
    catalog_base_url: str = "https://ollama.com"

    catalog_cache_ttl_seconds: int = 6 * 60 * 60
    request_timeout_seconds: float = 30.0
    max_concurrent_downloads: int = 3
    download_chunk_size: int = 1024 * 1024
    download_retries: int = 4

    api_host: str = "127.0.0.1"
    api_port: int = 8765
    api_cors_origins: list[str] = Field(default_factory=list)

    log_level: str = "INFO"

    @field_validator("mirror_dir", mode="before")
    @classmethod
    def _expand_mirror_dir(cls, value: object) -> object:
        if isinstance(value, str):
            return Path(value).expanduser()
        return value

    @field_validator("ollama_host", "registry_url", "catalog_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def blobs_dir(self) -> Path:
        return self.mirror_dir / "blobs"

    @property
    def manifests_dir(self) -> Path:
        return self.mirror_dir / "manifests"

    @property
    def cache_dir(self) -> Path:
        return self.mirror_dir / "cache"

    @property
    def locks_dir(self) -> Path:
        return self.mirror_dir / ".locks"

    @property
    def tags_cache_dir(self) -> Path:
        return self.cache_dir / "tags"

    @property
    def index_file(self) -> Path:
        return self.mirror_dir / "mirror-index.json"

    @property
    def index_lock_file(self) -> Path:
        return self.mirror_dir / ".mirror.lock"

    def ensure_directories(self) -> None:
        """Create the mirror directory layout if it does not exist."""
        for path in (
            self.mirror_dir,
            self.blobs_dir,
            self.manifests_dir,
            self.cache_dir,
            self.tags_cache_dir,
            self.locks_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

def reset_settings_cache() -> None:
    """Clear the cached settings (useful in tests)."""
    get_settings.cache_clear()