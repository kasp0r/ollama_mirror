"""Read, write and validate the user-editable configuration file.

Precedence (highest first):

1. Explicit constructor arguments
2. ``OLLAMA_MIRROR_*`` environment variables
3. ``.env`` in the current working directory
4. The user TOML file returned by :func:`config_file_path`
5. Built-in defaults

The TUI and ``ollama-mirror config`` commands use this module so they share
validation behaviour.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import tomllib
from pathlib import Path
from typing import Any, get_args, get_origin
from urllib.parse import urlparse

import httpx
import tomli_w
from pydantic import BaseModel, TypeAdapter, ValidationError

from .config import IsolatedSettings, Settings, config_file_path, reset_settings_cache
from .ollama import OllamaClient


class ConfigError(RuntimeError):
    """Raised when the configuration file cannot be read or written."""


class ConfigCheck(BaseModel):
    name: str
    ok: bool
    message: str
    warning: bool = False


class ConfigValidation(BaseModel):
    valid: bool
    path: str
    checks: list[ConfigCheck]


# Fields shown in the TUI configuration pane and accepted by `config set`.
EDITABLE_FIELDS: tuple[tuple[str, str], ...] = (
    ("mirror_dir", "Mirror directory"),
    ("ollama_models_dir", "Ollama models directory (optional, for disk usage)"),
    ("include_cloud", "Include :cloud / *-cloud tags"),
    ("ollama_host", "Default Ollama daemon URL"),
    ("ollama_deployments", "Additional Ollama deployments (name=URL, comma-separated)"),
    ("registry_url", "Registry URL"),
    ("catalog_base_url", "Catalog URL"),
    ("max_concurrent_downloads", "Concurrent downloads"),
    ("download_chunk_size", "Download chunk size (bytes)"),
    ("download_retries", "Download retries"),
    ("disk_space_reserve_bytes", "Minimum free disk reserve after downloads (bytes)"),
    ("request_timeout_seconds", "HTTP request timeout (seconds)"),
    ("catalog_cache_ttl_seconds", "Catalog cache TTL (seconds)"),
    ("api_host", "API bind host"),
    ("api_port", "API port"),
    ("api_cors_origins", "API CORS origins (comma-separated)"),
    ("api_auth_required", "Require the generated admin key for the legacy API"),
    ("api_allow_insecure_remote", "Allow an unauthenticated non-loopback API (unsafe)"),
    ("webui_enabled", "Enable the WebUI"),
    ("webui_session_ttl_hours", "WebUI session lifetime (hours)"),
    ("webui_cookie_secure", "Require HTTPS for the WebUI session cookie"),
    ("webui_audit_retention_days", "WebUI audit retention (days)"),
    ("webui_max_upload_bytes", "Maximum WebUI restore upload bytes (0 = unlimited)"),
    ("log_level", "Log level"),
)


def read_config_data(path: Path | None = None) -> dict[str, Any]:
    """Read the TOML file, returning an empty mapping if it does not exist."""
    path = path or config_file_path()
    if not path.exists():
        return {}
    if not path.is_file():
        raise ConfigError(f"Configuration path {path} is not a file")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Cannot read configuration file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Configuration file {path} must contain a TOML table")
    return data


def coerce_value(name: str, value: Any) -> Any:
    """Coerce a string/TOML value to the type declared on Settings."""
    field = Settings.model_fields.get(name)
    if field is None:
        raise ConfigError(f"Unknown setting: {name}")
    annotation = field.annotation
    if annotation is None:
        raise ConfigError(f"Setting {name} has no type information")
    if value == "" and type(None) in get_args(annotation):
        return None
    if get_origin(annotation) is list and isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                value = [item.strip() for item in text.split(",") if item.strip()]
        else:
            value = [item.strip() for item in text.split(",") if item.strip()]
    if get_origin(annotation) is dict and isinstance(value, str):
        text = value.strip()
        if not text:
            value = {}
        elif text.startswith("{"):
            try:
                value = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ConfigError(f"Invalid JSON object for {name}: {exc}") from exc
        else:
            mapping: dict[str, str] = {}
            for item in text.split(","):
                key, separator, item_value = item.strip().partition("=")
                if not separator or not key or not item_value:
                    raise ConfigError(f"{name} entries must use name=value syntax")
                mapping[key] = item_value
            value = mapping
    try:
        return TypeAdapter(annotation).validate_python(value)
    except ValidationError as exc:
        raise ConfigError(f"Invalid value for {name}: {exc}") from exc


def coerce_mapping(values: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(values) - set(Settings.model_fields))
    if unknown:
        raise ConfigError(f"Unknown setting(s): {', '.join(unknown)}")
    return {name: coerce_value(name, value) for name, value in values.items()}


def effective_values(settings: Settings) -> dict[str, Any]:
    """Return effective settings as JSON/TOML-serialisable values."""
    return settings.model_dump(mode="json")


def env_overrides() -> list[str]:
    """Return environment variables that override the config file."""
    return [
        f"OLLAMA_MIRROR_{name.upper()}"
        for name in Settings.model_fields
        if f"OLLAMA_MIRROR_{name.upper()}" in os.environ
    ]


def write_config_data(
    values: dict[str, Any],
    path: Path | None = None,
    merge: bool = True,
) -> Path:
    """Validate and atomically write configuration values.

    When ``merge`` is true, values are merged over the existing file.  A
    `.bak` copy of the previous file is kept.
    """
    path = path or config_file_path()
    existing = read_config_data(path) if merge else {}
    merged = {**existing, **values}
    coerced = coerce_mapping(merged)
    try:
        validated = IsolatedSettings(**coerced)
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration: {exc}") from exc

    data = validated.model_dump(mode="json", include=set(coerced))
    data = {key: value for key, value in data.items() if value is not None}
    data = {key: data[key] for key in sorted(data)}

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copy2(path, path.with_name(path.name + ".bak"))
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(tomli_w.dumps(data))
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ConfigError(f"Cannot write configuration file {path}: {exc}") from exc
    return path


def _check_mirror_dir(path: Path) -> ConfigCheck:
    path = path.expanduser()
    if path.exists():
        if not path.is_dir():
            return ConfigCheck(name="Mirror directory", ok=False, message=f"{path} is not a directory")
        if not os.access(path, os.W_OK):
            return ConfigCheck(name="Mirror directory", ok=False, message=f"{path} is not writable")
        usage = shutil.disk_usage(path)
        free_gb = usage.free / 1_000_000_000
        return ConfigCheck(
            name="Mirror directory",
            ok=True,
            message=f"{path} is writable ({free_gb:.1f} GB free)",
        )
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if os.access(parent, os.W_OK):
        return ConfigCheck(
            name="Mirror directory",
            ok=True,
            message=f"{path} will be created (parent {parent} is writable)",
        )
    return ConfigCheck(
        name="Mirror directory",
        ok=False,
        message=f"{path} cannot be created: {parent} is not writable",
    )


def _check_ollama_models_dir(path: Path | None) -> ConfigCheck:
    if path is None:
        return ConfigCheck(
            name="Ollama models directory",
            ok=True,
            message="Not set; the standard ~/.ollama/models is used when present",
        )
    if not path.exists():
        return ConfigCheck(
            name="Ollama models directory",
            ok=False,
            warning=True,
            message=f"{path} does not exist; Ollama disk usage will be unavailable",
        )
    if not path.is_dir():
        return ConfigCheck(
            name="Ollama models directory",
            ok=False,
            message=f"{path} is not a directory",
        )
    if not os.access(path, os.R_OK | os.X_OK):
        return ConfigCheck(
            name="Ollama models directory",
            ok=False,
            message=f"{path} is not readable",
        )
    return ConfigCheck(name="Ollama models directory", ok=True, message=f"{path} is readable")


def _check_url(name: str, value: str) -> ConfigCheck:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ConfigCheck(name=name, ok=False, message=f"Invalid URL: {value}")
    return ConfigCheck(name=name, ok=True, message=value)


async def _check_ollama(
    settings: Settings, name: str = "Ollama daemon", host: str | None = None
) -> ConfigCheck:
    ollama_host = host or settings.ollama_host
    try:
        check_settings = settings.model_copy(
            update={
                "ollama_host": ollama_host,
                "request_timeout_seconds": min(settings.request_timeout_seconds, 5.0),
            }
        )
        async with OllamaClient(check_settings) as client:
            version = await client.version()
        return ConfigCheck(
            name=name,
            ok=True,
            message=f"{ollama_host} is reachable (version {version})",
        )
    except Exception as exc:
        return ConfigCheck(
            name=name,
            ok=False,
            warning=True,
            message=f"{ollama_host} is unreachable: {exc}",
        )


async def _check_http(name: str, url: str) -> ConfigCheck:
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
            response = await client.get(url)
        if response.status_code >= 500:
            return ConfigCheck(
                name=name,
                ok=False,
                warning=True,
                message=f"{url} returned HTTP {response.status_code}",
            )
        return ConfigCheck(name=name, ok=True, message=f"{url} is reachable")
    except Exception as exc:
        return ConfigCheck(name=name, ok=False, warning=True, message=f"{url} is unreachable: {exc}")


async def validate_settings(
    values: dict[str, Any],
    check_network: bool = True,
    path: Path | None = None,
) -> ConfigValidation:
    """Validate configuration values and optionally test connectivity."""
    config_path = path or config_file_path()
    checks: list[ConfigCheck] = []
    try:
        coerced = coerce_mapping(values)
        settings = IsolatedSettings(**coerced)
    except (ConfigError, ValidationError) as exc:
        return ConfigValidation(
            valid=False,
            path=str(config_path),
            checks=[ConfigCheck(name="Schema", ok=False, message=str(exc))],
        )
    checks.append(ConfigCheck(name="Schema", ok=True, message="All values have valid types"))
    checks.append(_check_mirror_dir(settings.mirror_dir))
    checks.append(_check_ollama_models_dir(settings.ollama_models_dir))
    checks.append(_check_url("Registry URL", settings.registry_url))
    checks.append(_check_url("Catalog URL", settings.catalog_base_url))
    checks.append(_check_url("Ollama URL", settings.ollama_host))
    for name, host in settings.ollama_deployments.items():
        checks.append(_check_url(f"Ollama deployment {name}", host))

    if check_network:
        checks.extend(
            await asyncio.gather(
                _check_ollama(settings),
                *(
                    _check_ollama(settings, f"Ollama deployment {name}", host)
                    for name, host in settings.ollama_deployments.items()
                ),
                _check_http("Registry", f"{settings.registry_url.rstrip('/')}/v2/"),
                _check_http("Catalog", settings.catalog_base_url),
            )
        )
    else:
        checks.append(
            ConfigCheck(
                name="Network",
                ok=False,
                warning=True,
                message="Connectivity checks were skipped (offline mode)",
            )
        )

    return ConfigValidation(
        valid=all(check.ok or check.warning for check in checks),
        path=str(config_path),
        checks=checks,
    )


__all__ = [
    "EDITABLE_FIELDS",
    "ConfigCheck",
    "ConfigError",
    "ConfigValidation",
    "coerce_mapping",
    "coerce_value",
    "config_file_path",
    "effective_values",
    "env_overrides",
    "read_config_data",
    "reset_settings_cache",
    "validate_settings",
    "write_config_data",
]
