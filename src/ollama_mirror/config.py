"""Application configuration.

All settings can be overridden with environment variables prefixed with
``OLLAMA_MIRROR_`` (for example ``OLLAMA_MIRROR_MIRROR_DIR``) or with a
local ``.env`` file.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from platformdirs import user_config_dir
from pydantic import Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

DEFAULT_MIRROR_DIR = Path("./data/ollama_mirror")
CONFIG_FILE_ENV = "OLLAMA_MIRROR_CONFIG_FILE"


def config_file_path() -> Path:
    """Return the user-writable TOML configuration path.

    ``OLLAMA_MIRROR_CONFIG_FILE`` overrides the default XDG location.  The
    file is optional; environment variables and ``.env`` take precedence.
    """
    override = os.environ.get(CONFIG_FILE_ENV)
    if override:
        return Path(override).expanduser()
    return Path(user_config_dir("ollama-mirror")) / "config.toml"


class Settings(BaseSettings):
    """Runtime settings for the mirror, daemon, catalog and API."""

    model_config = SettingsConfigDict(
        env_prefix="OLLAMA_MIRROR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        enable_decoding=False,
    )

    mirror_dir: Path = Field(default=DEFAULT_MIRROR_DIR)
    ollama_models_dir: Path | None = None
    include_cloud: bool = False
    ollama_host: str = Field(default="http://127.0.0.1:11434", min_length=1)
    ollama_deployments: dict[str, str] = Field(default_factory=dict)
    registry_url: str = Field(default="https://registry.ollama.ai", min_length=1)
    catalog_base_url: str = Field(default="https://ollama.com", min_length=1)

    catalog_cache_ttl_seconds: int = Field(default=6 * 60 * 60, ge=0)
    request_timeout_seconds: float = Field(default=30.0, gt=0)
    max_concurrent_downloads: int = Field(default=3, ge=1, le=64)
    download_chunk_size: int = Field(default=1024 * 1024, ge=4096)
    download_retries: int = Field(default=4, ge=0, le=20)
    disk_space_reserve_bytes: int = Field(default=1_000_000_000, ge=0)

    api_host: str = Field(default="127.0.0.1", min_length=1)
    api_port: int = Field(default=8765, ge=1, le=65535)
    api_cors_origins: list[str] = Field(default_factory=list)
    api_auth_required: bool = True
    api_allow_insecure_remote: bool = False

    webui_enabled: bool = True
    webui_session_ttl_hours: int = Field(default=12, ge=1, le=168)
    webui_cookie_secure: bool = False
    webui_audit_retention_days: int = Field(default=90, ge=1, le=3650)
    webui_max_upload_bytes: int = Field(
        default=0, ge=0, description="Maximum restore upload size; 0 is unlimited"
    )

    log_level: str = "INFO"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            TomlConfigSettingsSource(settings_cls, toml_file=config_file_path()),
            file_secret_settings,
        )

    @field_validator("mirror_dir", mode="before")
    @classmethod
    def _expand_mirror_dir(cls, value: object) -> object:
        if isinstance(value, str):
            return Path(value).expanduser()
        return value

    @field_validator("ollama_models_dir", mode="before")
    @classmethod
    def _expand_ollama_models_dir(cls, value: object) -> object:
        if value is None or value == "":
            return None
        if isinstance(value, str):
            return Path(value).expanduser()
        return value

    @field_validator("ollama_deployments", mode="before")
    @classmethod
    def _parse_ollama_deployments(cls, value: object) -> object:
        """Accept a TOML table, JSON object or comma-separated name=URL list."""
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return {}
        if text.startswith("{"):
            try:
                return json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid Ollama deployments JSON: {exc}") from exc
        deployments: dict[str, str] = {}
        for item in text.split(","):
            name, separator, host = item.strip().partition("=")
            if not separator or not name or not host:
                raise ValueError("Ollama deployments must use name=http://host:port entries")
            deployments[name] = host
        return deployments

    @field_validator("ollama_deployments")
    @classmethod
    def _validate_ollama_deployments(cls, value: dict[str, str]) -> dict[str, str]:
        deployments: dict[str, str] = {}
        for name, host in value.items():
            if name == "default":
                raise ValueError("The Ollama deployment name 'default' is reserved")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
                raise ValueError(f"Invalid Ollama deployment name: {name!r}")
            parsed = urlparse(host.rstrip("/"))
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError(f"Invalid URL for Ollama deployment {name!r}: {host!r}")
            deployments[name] = host.rstrip("/")
        return deployments

    @field_validator("ollama_host", "registry_url", "catalog_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("api_cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("["):
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    pass
            return [item.strip() for item in text.split(",") if item.strip()]
        return value

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("log_level must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
        return level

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
    def state_dir(self) -> Path:
        return self.mirror_dir / "state"

    @property
    def webui_database(self) -> Path:
        return self.state_dir / "webui.sqlite3"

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
            self.state_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


class IsolatedSettings(Settings):
    """Settings loaded only from explicit arguments and defaults.

    Used to validate config values independently and to let the TUI start in
    a repair mode when the on-disk config is invalid.
    """

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def resolve_ollama_models_dir(settings: Settings) -> Path | None:
    """Best-effort location of the Ollama daemon's model store.

    An explicit ``ollama_models_dir``/``OLLAMA_MODELS`` wins.  Otherwise the
    standard per-user location is used when it exists.  A remote daemon's
    filesystem cannot be discovered through the API, so callers should show
    the disk as unknown rather than guessing.
    """
    if settings.ollama_models_dir is not None:
        return settings.ollama_models_dir.expanduser()
    env_path = os.environ.get("OLLAMA_MODELS")
    if env_path:
        return Path(env_path).expanduser()
    default = Path.home() / ".ollama" / "models"
    return default if default.exists() else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Clear the cached settings (useful in tests)."""
    get_settings.cache_clear()
