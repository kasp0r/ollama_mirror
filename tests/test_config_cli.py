from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from ollama_mirror.cli import app
from ollama_mirror.config import CONFIG_FILE_ENV
from ollama_mirror.config_service import read_config_data


def test_config_cli_set_show_validate_unset(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    env = {CONFIG_FILE_ENV: str(path)}
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["config", "set", "max_concurrent_downloads=4", f"mirror_dir={tmp_path / 'mirror'}"],
        env=env,
    )
    assert result.exit_code == 0
    assert read_config_data(path)["max_concurrent_downloads"] == 4

    result = runner.invoke(app, ["config", "show", "--file-only"], env=env)
    assert result.exit_code == 0
    assert "max_concurrent_downloads" in result.output

    result = runner.invoke(app, ["config", "validate", "--offline"], env=env)
    assert result.exit_code == 0
    assert "Schema" in result.output

    result = runner.invoke(app, ["config", "unset", "max_concurrent_downloads"], env=env)
    assert result.exit_code == 0
    assert "max_concurrent_downloads" not in read_config_data(path)


def test_config_cli_rejects_invalid_value(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["config", "set", "max_concurrent_downloads=0"],
        env={CONFIG_FILE_ENV: str(path)},
    )
    assert result.exit_code == 1
    assert not path.exists()
