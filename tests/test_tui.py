from __future__ import annotations

from pathlib import Path

import pytest
from rich.text import Text
from textual.widgets import Input, ProgressBar, Static

from ollama_mirror.catalog import OllamaCatalog
from ollama_mirror.config import CONFIG_FILE_ENV, Settings
from ollama_mirror.config_service import read_config_data
from ollama_mirror.models import (
    CatalogModel,
    LocalModel,
    MirrorModel,
    ModelTag,
    ProgressEvent,
)
from ollama_mirror.service import MirrorService
from ollama_mirror.tui.app import (
    ConfirmScreen,
    MirrorApp,
    MirrorTree,
    ModelNodeData,
    PathPromptScreen,
)
from ollama_mirror.tui.config import ConfigScreen


def make_tag(name: str, size: int = 2_500_000_000) -> ModelTag:
    model, _, short = name.partition(":")
    return ModelTag(
        name=name,
        model=model,
        tag=short or "latest",
        size_bytes=size,
        size_display=f"{size / 1e9:.1f}GB",
        context_display="40K",
    )


def make_entry(model: str, tag: str) -> MirrorModel:
    return MirrorModel(
        key=f"registry.ollama.ai/library/{model}:{tag}",
        name=model,
        namespace="library",
        tag=tag,
        registry="registry.ollama.ai",
        manifest_digest="sha256:" + "a" * 64,
        manifest_path=f"manifests/registry.ollama.ai/library/{model}/{tag}.json",
    )


def label_text(node) -> str:
    label = node.label
    return label.plain if isinstance(label, Text) else str(label)


def label_has_style(node, color: str) -> bool:
    label = node.label
    if not isinstance(label, Text):
        return False
    return any(
        color in str(span.style) and label.plain[span.start : span.end].strip()
        for span in label.spans
    )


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
        tree = app.query_one("#models", MirrorTree)
        assert len(tree.root.children) == 0
        assert app.title == "Ollama Mirror"
        storage = str(app.query_one("#storage", Static).render())
        ollama_storage = str(app.query_one("#ollama-storage", Static).render())
        assert "Mirror disk:" in storage
        assert "Mirrored models:" in storage
        assert "Ollama disk" in ollama_storage
        assert str(tmp_path) in ollama_storage


@pytest.mark.asyncio
async def test_tree_shows_mirrored_and_local_status(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [
            CatalogModel(name="mistral", description="test"),
            CatalogModel(name="llama3", description="test"),
            CatalogModel(name="qwen3", description="test"),
        ]

    async def fake_mirror_models(self) -> list[MirrorModel]:
        return [make_entry("qwen3", "4b")]

    async def fake_local(self) -> list[LocalModel]:
        return [LocalModel(name="qwen3:4b"), LocalModel(name="llama3:8b")]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(MirrorService, "mirror_models", fake_mirror_models)
    monkeypatch.setattr(MirrorService, "daemon_models", fake_local)
    app = MirrorApp(settings)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        tree = app.query_one("#models", MirrorTree)
        names = [node.data.name for node in tree.root.children if isinstance(node.data, ModelNodeData)]
        assert names == ["qwen3", "llama3", "mistral"]

        qwen_node = app.model_nodes["qwen3"]
        assert "qwen3" in label_text(qwen_node)
        assert label_has_style(qwen_node, "green")
        assert label_has_style(qwen_node, "cyan")
        assert "mirror: 4b" in label_text(qwen_node)
        assert "ollama: 4b" in label_text(qwen_node)
        assert "qwen3:4b" in app.tag_nodes
        assert app.tag_nodes["qwen3:4b"].parent is qwen_node

        llama_node = app.model_nodes["llama3"]
        assert label_has_style(llama_node, "cyan")
        assert not label_has_style(llama_node, "green")


@pytest.mark.asyncio
async def test_tree_expands_and_loads_tags(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    tag_requests: list[str] = []

    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test")]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        tag_requests.append(name)
        return [make_tag("qwen3:4b"), make_tag("qwen3:8b", 5_200_000_000)]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(OllamaCatalog, "get_tags", fake_tags)
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        node = app.model_nodes["qwen3"]
        node.expand()
        for _ in range(10):
            await pilot.pause()
            if "qwen3" in app.tags_by_model:
                break
        assert tag_requests == ["qwen3"]
        assert set(app.tag_nodes) == {"qwen3:4b", "qwen3:8b"}
        assert all(node.children)

        node.collapse()
        node.expand()
        for _ in range(5):
            await pilot.pause()
        assert tag_requests == ["qwen3"]


@pytest.mark.asyncio
async def test_tree_selection_and_mirroring(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test")]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        return [make_tag("qwen3:4b"), make_tag("qwen3:8b", 5_200_000_000)]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(OllamaCatalog, "get_tags", fake_tags)
    app = MirrorApp(settings)
    captured: list[list[str]] = []
    app.run_mirror = captured.append  # type: ignore[method-assign]
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.current_model == "qwen3"
        await pilot.press("space")
        assert app.selected == {"qwen3"}
        await pilot.press("m")
        for _ in range(10):
            await pilot.pause()
            if isinstance(app.screen, ConfirmScreen):
                break
        assert isinstance(app.screen, ConfirmScreen)
        assert "1 tag(s) across 1 model(s)" in app.screen.message
        await pilot.press("y")
        await pilot.pause()
        assert captured == [["qwen3:latest"]]

        node = app.model_nodes["qwen3"]
        node.expand()
        for _ in range(10):
            await pilot.pause()
            if "qwen3" in app.tags_by_model:
                break
        tree = app.query_one("#models", MirrorTree)
        tree.move_cursor(app.tag_nodes["qwen3:4b"])
        await pilot.pause()
        await pilot.press("space")
        assert app.selected_tags == {"qwen3:4b"}
        await pilot.press("m")
        for _ in range(10):
            await pilot.pause()
            if isinstance(app.screen, ConfirmScreen):
                break
        assert isinstance(app.screen, ConfirmScreen)
        assert "1 tag(s) across 1 model(s)" in app.screen.message
        await pilot.press("y")
        await pilot.pause()
        assert captured[-1] == ["qwen3:4b"]

        # Enter on a tag only toggles selection; m starts the mirror.
        app.action_clear_selection()
        tree.move_cursor(app.tag_nodes["qwen3:8b"])
        await pilot.pause()
        await pilot.press("enter")
        assert app.selected_tags == {"qwen3:8b"}
        await pilot.press("m")
        for _ in range(10):
            await pilot.pause()
            if isinstance(app.screen, ConfirmScreen):
                break
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("y")
        await pilot.pause()
        assert captured[-1] == ["qwen3:8b"]


@pytest.mark.asyncio
async def test_mirror_all_tags_shortcut(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test")]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        return [make_tag("qwen3:4b"), make_tag("qwen3:8b", 5_200_000_000)]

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
        assert "2 tag(s)" in app.screen.message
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
    entry = make_entry("qwen3", "4b")

    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test")]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        return [make_tag("qwen3:4b"), make_tag("qwen3:8b", 5_200_000_000)]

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

        node = app.model_nodes["qwen3"]
        node.expand()
        for _ in range(10):
            await pilot.pause()
            if "qwen3" in app.tags_by_model:
                break
        tree = app.query_one("#models", MirrorTree)
        tree.move_cursor(app.tag_nodes["qwen3:4b"])
        await pilot.pause()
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


@pytest.mark.asyncio
async def test_tui_config_save(
    settings: Settings, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('unknown_setting = "drop me"\n')
    monkeypatch.setenv(CONFIG_FILE_ENV, str(config_path))

    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return []

    async def fake_local(self, target: str | None = None) -> list[LocalModel]:
        return []

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(MirrorService, "daemon_models", fake_local)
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
async def test_cloud_tags_are_hidden_by_default(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [
            CatalogModel(name="qwen3", description="test"),
            CatalogModel(name="cloud-only", description="test"),
        ]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        if name == "cloud-only":
            return [make_tag("cloud-only:cloud")]
        return [
            make_tag("qwen3:4b"),
            make_tag("qwen3:cloud"),
            make_tag("qwen3:8b-cloud", 5_200_000_000),
        ]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(OllamaCatalog, "get_tags", fake_tags)
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.show_cloud is False
        assert "qwen3" in app.model_nodes
        assert "cloud-only" in app.model_nodes

        app.model_nodes["qwen3"].expand()
        for _ in range(10):
            await pilot.pause()
            if "qwen3" in app.tags_by_model:
                break
        assert "qwen3:4b" in app.tag_nodes
        assert "qwen3:cloud" not in app.tag_nodes
        assert "qwen3:8b-cloud" not in app.tag_nodes

        app.model_nodes["cloud-only"].expand()
        for _ in range(10):
            await pilot.pause()
            if "cloud-only" not in app.model_nodes:
                break
        assert "cloud-only" not in app.model_nodes

        await pilot.press("C")
        await pilot.pause()
        assert app.show_cloud is True
        assert "cloud-only" in app.model_nodes
        assert "qwen3:cloud" in app.tag_nodes
        assert "qwen3:8b-cloud" in app.tag_nodes

        await pilot.press("C")
        await pilot.pause()
        assert app.show_cloud is False
        assert "qwen3:cloud" not in app.tag_nodes


@pytest.mark.asyncio
async def test_hiding_cloud_prunes_hidden_selection(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="cloud-only", description="test")]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        return [make_tag("cloud-only:cloud")]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(OllamaCatalog, "get_tags", fake_tags)
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        # Select the family before its tags load, so it is still visible.
        await pilot.press("space")
        assert app.selected == {"cloud-only"}

        # Loading tags reveals the model is cloud-only and hides it; the
        # selection must be pruned so it cannot act on an invisible model.
        app.model_nodes["cloud-only"].expand()
        for _ in range(10):
            await pilot.pause()
            if "cloud-only" in app.tags_by_model:
                break
        assert "cloud-only" not in app.model_nodes
        assert app.selected == set()

        # Selecting while visible, then toggling cloud off, also prunes it.
        await pilot.press("C")
        await pilot.pause()
        assert app.show_cloud is True
        await pilot.press("space")
        assert app.selected == {"cloud-only"}
        await pilot.press("C")
        await pilot.pause()
        assert app.show_cloud is False
        assert app.selected == set()


@pytest.mark.asyncio
async def test_right_arrow_does_not_expand_leaf(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test")]

    async def fake_tags(self, name: str, refresh: bool = False) -> list[ModelTag]:
        return [make_tag("qwen3:4b"), make_tag("qwen3:8b", 5_200_000_000)]

    async def fake_local(self) -> list[LocalModel]:
        return []

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(OllamaCatalog, "get_tags", fake_tags)
    monkeypatch.setattr(MirrorService, "daemon_models", fake_local)
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        tree = app.query_one("#models", MirrorTree)
        model_node = app.model_nodes["qwen3"]
        model_node.expand()
        for _ in range(10):
            await pilot.pause()
            if "qwen3" in app.tags_by_model:
                break
        tag_node = app.tag_nodes["qwen3:4b"]
        tree.move_cursor(tag_node)
        await pilot.pause()

        # Right on a leaf must not mark it expanded; a single left then
        # returns the cursor to the parent model node.
        await pilot.press("right")
        assert tag_node.is_expanded is False
        await pilot.press("left")
        assert tree.cursor_node is model_node


@pytest.mark.asyncio
async def test_import_shortcut(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = make_entry("qwen3", "4b")

    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return [CatalogModel(name="qwen3", description="test")]

    async def fake_mirror_models(self) -> list[MirrorModel]:
        return [entry]

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(MirrorService, "mirror_models", fake_mirror_models)
    app = MirrorApp(settings)
    captured: list[list] = []
    app.run_import = captured.append  # type: ignore[method-assign]
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.current_model == "qwen3"
        await pilot.press("i")
        await pilot.pause()
        assert len(captured) == 1
        assert [ref.display_name for ref in captured[0]] == ["qwen3:4b"]


@pytest.mark.asyncio
async def test_command_palette_backup_restore(
    settings: Settings, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return []

    async def fake_local(self) -> list:
        return []

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    monkeypatch.setattr(MirrorService, "daemon_models", fake_local)
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        commands = {command.title: command for command in app.get_system_commands(app.screen)}
        assert "Backup mirror" in commands
        assert "Restore mirror" in commands
        assert "Mirror all tags" in commands
        assert "Toggle cloud tags" in commands

        backups: list[Path] = []
        app.run_backup = backups.append  # type: ignore[method-assign]
        app.action_backup()
        await pilot.pause()
        assert isinstance(app.screen, PathPromptScreen)
        backup_path = tmp_path / "backup.tar"
        app.screen.query_one("#prompt-input", Input).value = str(backup_path)
        await pilot.click("#ok")
        await pilot.pause()
        assert backups == [backup_path]

        restores: list[Path] = []
        app.run_restore = restores.append  # type: ignore[method-assign]
        app.action_restore()
        await pilot.pause()
        assert isinstance(app.screen, PathPromptScreen)
        app.screen.query_one("#prompt-input", Input).value = str(backup_path)
        await pilot.click("#ok")
        await pilot.pause()
        assert restores == [backup_path]


@pytest.mark.asyncio
async def test_progress_aggregates_concurrent_downloads(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_models(self, refresh: bool = False, sort: str = "popular") -> list:
        return []

    monkeypatch.setattr(OllamaCatalog, "get_models", fake_models)
    app = MirrorApp(settings)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        bar = app.query_one("#progress", ProgressBar)

        def download(digest: str, completed: int, total: int) -> ProgressEvent:
            return ProgressEvent(
                kind="download", digest=digest, completed=completed, total=total
            )

        # Two blobs download concurrently; the bar must aggregate both rather
        # than jumping between their individual totals.
        app._on_progress(download("sha256:" + "a" * 64, 50, 100))
        assert bar.total == 100
        assert bar.progress == 50
        app._on_progress(download("sha256:" + "b" * 64, 25, 50))
        assert bar.total == 150
        assert bar.progress == 75
        app._on_progress(download("sha256:" + "a" * 64, 80, 100))
        assert bar.total == 150
        assert bar.progress == 105

        # A new operation resets the aggregate.
        app._reset_progress()
        assert app._progress_tasks == {}
        assert bar.progress == 0
