from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import respx

from ollama_mirror.config import CONFIG_FILE_ENV, Settings, reset_settings_cache
from ollama_mirror.config_service import (
    ConfigError,
    read_config_data,
    validate_settings,
    write_config_data,
)


def test_write_read_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    monkeypatch.setenv(CONFIG_FILE_ENV, str(path))
    written = write_config_data(
        {
            "mirror_dir": str(tmp_path / "mirror"),
            "max_concurrent_downloads": "5",
            "api_cors_origins": "https://a.example, https://b.example",
        },
        path=path,
    )
    assert written == path
    assert path.stat().st_mode & 0o777 == 0o600
    data = read_config_data(path)
    assert data == {
        "api_cors_origins": ["https://a.example", "https://b.example"],
        "max_concurrent_downloads": 5,
        "mirror_dir": str(tmp_path / "mirror"),
    }

    reset_settings_cache()
    settings = Settings()
    assert settings.max_concurrent_downloads == 5
    assert settings.mirror_dir == tmp_path / "mirror"
    assert settings.api_cors_origins == ["https://a.example", "https://b.example"]

    monkeypatch.setenv("OLLAMA_MIRROR_MAX_CONCURRENT_DOWNLOADS", "9")
    assert Settings().max_concurrent_downloads == 9


def test_settings_accepts_comma_separated_cors_and_log_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        'api_cors_origins = "https://a.example,https://b.example"\n'
        'log_level = "debug"\n'
    )
    monkeypatch.setenv(CONFIG_FILE_ENV, str(path))
    settings = Settings()
    assert settings.api_cors_origins == ["https://a.example", "https://b.example"]
    assert settings.log_level == "DEBUG"


def test_named_ollama_deployments_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    monkeypatch.setenv(CONFIG_FILE_ENV, str(path))
    write_config_data(
        {
            "ollama_deployments": (
                "office=http://office.test:11434,edge=https://edge.test/"
            )
        },
        path=path,
    )
    assert read_config_data(path)["ollama_deployments"] == {
        "office": "http://office.test:11434",
        "edge": "https://edge.test",
    }
    settings = Settings()
    assert settings.ollama_deployments["office"] == "http://office.test:11434"
    assert settings.ollama_deployments["edge"] == "https://edge.test"

    with pytest.raises(ConfigError, match="reserved"):
        write_config_data(
            {"ollama_deployments": "default=http://other.test"}, path=path
        )


def test_write_merges_and_backs_up(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    write_config_data({"max_concurrent_downloads": 2}, path=path)
    write_config_data({"api_port": 9000}, path=path)
    data = read_config_data(path)
    assert data == {"api_port": 9000, "max_concurrent_downloads": 2}
    assert path.with_name(path.name + ".bak").is_file()


def test_invalid_values_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    with pytest.raises(ConfigError):
        write_config_data({"max_concurrent_downloads": 0}, path=path)
    with pytest.raises(ConfigError, match="Unknown setting"):
        write_config_data({"not_a_setting": "value"}, path=path)


def test_validate_offline(tmp_path: Path) -> None:
    result = asyncio.run(
        validate_settings(
            {"mirror_dir": str(tmp_path / "mirror"), "max_concurrent_downloads": 2},
            check_network=False,
        )
    )
    assert result.valid
    assert any(check.name == "Schema" and check.ok for check in result.checks)
    assert any(check.name == "Network" and check.warning for check in result.checks)


def test_validate_rejects_bad_url(tmp_path: Path) -> None:
    result = asyncio.run(
        validate_settings(
            {"mirror_dir": str(tmp_path), "registry_url": "not-a-url"},
            check_network=False,
        )
    )
    assert not result.valid
    assert any(check.name == "Registry URL" and not check.ok for check in result.checks)


@respx.mock
def test_validate_network() -> None:
    respx.get("http://ollama.test/api/version").respond(200, json={"version": "0.40.25"})
    respx.get("https://registry.test/v2/").respond(200)
    respx.get("https://catalog.test").respond(200)
    result = asyncio.run(
        validate_settings(
            {
                "mirror_dir": "/tmp/ollama-mirror-config-test",
                "ollama_host": "http://ollama.test",
                "registry_url": "https://registry.test",
                "catalog_base_url": "https://catalog.test",
            },
            check_network=True,
        )
    )
    assert result.valid
    assert any(check.name == "Ollama daemon" and check.ok for check in result.checks)
    assert any(check.name == "Registry" and check.ok for check in result.checks)
    assert any(check.name == "Catalog" and check.ok for check in result.checks)


@respx.mock
def test_validate_network_failures_are_warnings() -> None:
    respx.get("http://ollama.test/api/version").mock(side_effect=RuntimeError("offline"))
    respx.get("https://registry.test/v2/").mock(side_effect=RuntimeError("offline"))
    respx.get("https://catalog.test").mock(side_effect=RuntimeError("offline"))
    result = asyncio.run(
        validate_settings(
            {
                "mirror_dir": "/tmp/ollama-mirror-config-test",
                "ollama_host": "http://ollama.test",
                "registry_url": "https://registry.test",
                "catalog_base_url": "https://catalog.test",
            },
            check_network=True,
        )
    )
    assert result.valid
    assert any(check.warning for check in result.checks)


def test_ollama_models_dir_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    monkeypatch.setenv(CONFIG_FILE_ENV, str(path))
    models_dir = tmp_path / "ollama-models"
    models_dir.mkdir()
    write_config_data({"ollama_models_dir": str(models_dir)}, path=path)
    reset_settings_cache()
    assert Settings().ollama_models_dir == models_dir
