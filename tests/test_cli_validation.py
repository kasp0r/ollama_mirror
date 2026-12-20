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
