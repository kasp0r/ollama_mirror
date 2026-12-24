from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from ollama_mirror.cli import app


def test_invalid_model_reference_is_friendly(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_MIRROR_MIRROR_DIR", str(tmp_path / "mirror"))
    runner = CliRunner()
    result = runner.invoke(app, ["mirror", "pull", "bad name"])
    assert result.exit_code == 2
    assert "Invalid model reference" in result.output
    assert "Traceback" not in result.output


def test_invalid_catalog_sort_is_friendly(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_MIRROR_MIRROR_DIR", str(tmp_path / "mirror"))
    runner = CliRunner()
    result = runner.invoke(app, ["catalog", "list", "--sort", "bogus"])
    assert result.exit_code != 0
    assert "sort must be" in result.output
    assert "Traceback" not in result.output


def test_serve_host_override_cannot_bypass_remote_auth_guard(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_MIRROR_MIRROR_DIR", str(tmp_path / "mirror"))
    monkeypatch.setenv("OLLAMA_MIRROR_API_AUTH_REQUIRED", "false")
    monkeypatch.setenv("OLLAMA_MIRROR_API_ALLOW_INSECURE_REMOTE", "false")
    result = CliRunner().invoke(app, ["serve", "--host", "0.0.0.0"])
    assert result.exit_code != 0
    assert isinstance(result.exception, RuntimeError)
    assert "unauthenticated non-loopback" in str(result.exception)
