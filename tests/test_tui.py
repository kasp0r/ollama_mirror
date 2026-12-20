from __future__ import annotations

import pytest
from textual.widgets import DataTable, Input, Static

from ollama_mirror.catalog import OllamaCatalog
from ollama_mirror.config import CONFIG_FILE_ENV, Settings
from ollama_mirror.config_service import read_config_data
from ollama_mirror.models import CatalogModel, LocalModel, MirrorModel, ModelTag
from ollama_mirror.service import MirrorService
from ollama_mirror.tui.app import ConfirmScreen, MirrorApp, TagScreen
from ollama_mirror.tui.config import ConfigScreen


@pytest.mark.asyncio
async def test_tui_mounts(
    settings: Settings, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return []

    async def fake_local(self) -> list:
        return []

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(MirrorService, "daemon_models", fake_local)
    settings.ollama_models_dir = tmp_path
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.query_one("#models", DataTable).row_count == 0
        assert app.title == "Ollama Mirror"
        storage = str(app.query_one("#storage", Static).render())
        ollama_storage = str(app.query_one("#ollama-storage", Static).render())
        assert "Mirror disk:" in storage
        assert "Mirrored models:" in storage
        assert "Ollama disk" in ollama_storage
        assert str(tmp_path) in ollama_storage


@pytest.mark.asyncio
async def test_tui_config_save(
    settings: Settings, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('unknown_setting = "drop me"\n')
    monkeypatch.setenv(CONFIG_FILE_ENV, str(config_path))
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 50)) as pilot:
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ConfigScreen)
        new_mirror = tmp_path / "new-mirror"
        screen.query_one("#cfg-mirror_dir", Input).value = str(new_mirror)
        await pilot.click("#save")
        await pilot.pause()
        assert not isinstance(app.screen, ConfigScreen)
        saved = read_config_data(config_path)
        assert saved["mirror_dir"] == str(new_mirror)
        assert "unknown_setting" not in saved
        assert app.settings.mirror_dir == new_mirror


@pytest.mark.asyncio
async def test_tag_picker_multi_select(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    tag_requests: list[str] = []

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        tag_requests.append(name)
        return [
            ModelTag(
                name="qwen3:4b",
                model="qwen3",
                tag="4b",
                size_bytes=2_500_000_000,
                size_display="2.5GB",
                context_display="256K",
            ),
            ModelTag(
                name="qwen3:8b",
                model="qwen3",
                tag="8b",
                size_bytes=5_200_000_000,
                size_display="5.2GB",
                context_display="40K",
            ),
        ]

    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test", parameter_sizes=["4b", "8b"])]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(OllamaCatalog, "get_tags", fake_tags)
    app = MirrorApp(settings)
    captured: list[list[str]] = []
    app.run_mirror = captured.append  # type: ignore[method-assign]
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.current_model == "qwen3"
        await pilot.press("enter")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, TagScreen)
        for _ in range(10):
            await pilot.pause()
            if screen.tag_order:
                break
        assert screen.tag_order == ["qwen3:4b", "qwen3:8b"]

        screen.current_tag = "qwen3:4b"
        await pilot.press("space")
        assert screen.selected == {"qwen3:4b"}
        assert "1 selected" in str(screen.query_one("#tag-summary", Static).render())

        screen.current_tag = "qwen3:8b"
        screen.action_toggle_select()
        assert screen.selected == {"qwen3:4b", "qwen3:8b"}
        await pilot.press("enter")
        await pilot.pause()
        assert captured == [["qwen3:4b", "qwen3:8b"]]
        # The tag table must not leak row events into the main model table.
        assert app.current_model == "qwen3"
        assert tag_requests == ["qwen3"]

        # Reopen the picker and verify the p and a shortcuts.
        app.current_model = "qwen3"
        await pilot.press("enter")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, TagScreen)
        await pilot.press("a")
        await pilot.pause()
        assert screen.selected == {"qwen3:4b", "qwen3:8b"}
        await pilot.press("p")
        await pilot.pause()
        assert captured[-1] == ["qwen3:4b", "qwen3:8b"]
        assert tag_requests == ["qwen3", "qwen3"]


@pytest.mark.asyncio
async def test_mirror_all_tags_shortcut(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test")]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        return [
            ModelTag(
                name="qwen3:4b",
                model="qwen3",
                tag="4b",
                size_bytes=2_500_000_000,
            ),
            ModelTag(
                name="qwen3:8b",
                model="qwen3",
                tag="8b",
                size_bytes=5_200_000_000,
            ),
        ]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(OllamaCatalog, "get_tags", fake_tags)
    app = MirrorApp(settings)
    captured: list[list[str]] = []
    app.run_mirror = captured.append  # type: ignore[method-assign]
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("P")
        for _ in range(10):
            await pilot.pause()
            if isinstance(app.screen, ConfirmScreen):
                break
        assert isinstance(app.screen, ConfirmScreen)
        assert "2 tags" in app.screen.message
        assert "7.7 GB" in app.screen.message

        await pilot.press("n")
        await pilot.pause()
        assert captured == []

        await pilot.press("P")
        for _ in range(10):
            await pilot.pause()
            if isinstance(app.screen, ConfirmScreen):
                break
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("y")
        await pilot.pause()
        assert captured == [["qwen3:4b", "qwen3:8b"]]


@pytest.mark.asyncio
async def test_delete_shortcuts(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = MirrorModel(
        key="registry.ollama.ai/library/qwen3:4b",
        name="qwen3",
        namespace="library",
        tag="4b",
        registry="registry.ollama.ai",
        manifest_digest="sha256:" + "a" * 64,
        manifest_path="manifests/registry.ollama.ai/library/qwen3/4b.json",
    )

    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test")]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        return [
            ModelTag(name="qwen3:4b", model="qwen3", tag="4b", size_bytes=2_500_000_000),
            ModelTag(name="qwen3:8b", model="qwen3", tag="8b", size_bytes=5_200_000_000),
        ]

    async def fake_mirror_models(self) -> list[MirrorModel]:
        return [entry]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(OllamaCatalog, "get_tags", fake_tags)
    monkeypatch.setattr(MirrorService, "mirror_models", fake_mirror_models)
    app = MirrorApp(settings)
    captured: list[list] = []
    app.run_remove = captured.append  # type: ignore[method-assign]
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("d")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        assert "qwen3:4b" in app.screen.message
        await pilot.press("y")
        await pilot.pause()
        assert len(captured) == 1
        assert [ref.display_name for ref in captured[0]] == ["qwen3:4b"]

        app.current_model = "qwen3"
        await pilot.press("enter")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, TagScreen)
        await pilot.press("d")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmScreen)
        assert "qwen3:4b" in app.screen.message
        await pilot.press("y")
        await pilot.pause()
        assert len(captured) == 2
        assert [ref.display_name for ref in captured[1]] == ["qwen3:4b"]


@pytest.mark.asyncio
async def test_select_ollama_models_shortcut(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [
            CatalogModel(name="qwen3", description="test"),
            CatalogModel(name="llama3", description="test"),
            CatalogModel(name="mistral", description="test"),
        ]

    async def fake_local(self) -> list[LocalModel]:
        return [
            LocalModel(name="qwen3:4b"),
            LocalModel(name="llama3:8b"),
            LocalModel(name="some-user/custom:latest"),
        ]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(MirrorService, "daemon_models", fake_local)
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("l")
        await pilot.pause()
        assert app.selected == {"qwen3", "llama3"}
        await pilot.press("l")
        await pilot.pause()
        assert app.selected == set()
