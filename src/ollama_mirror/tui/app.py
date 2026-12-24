"""Textual terminal UI for browsing, mirroring and restoring models."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult, ScreenError, SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.screen import ModalScreen, Screen
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    ProgressBar,
    RichLog,
    Select,
    Static,
    Tree,
)
from textual.widgets.tree import TreeNode

from ..config import Settings, get_settings, reset_settings_cache
from ..models import (
    CatalogModel,
    LocalModel,
    MirrorModel,
    MirrorStats,
    ModelQuery,
    ModelTag,
    ProgressEvent,
    is_cloud_tag_name,
    utcnow,
)
from ..references import ModelRef
from ..service import MirrorService, parse_refs
from .config import ConfigScreen

CAPABILITY_OPTIONS = [
    ("All capabilities", "all"),
    ("Tools", "tools"),
    ("Vision", "vision"),
    ("Thinking", "thinking"),
    ("Embedding", "embedding"),
    ("Code", "code"),
]
SIZE_OPTIONS = [
    ("Any size", "all"),
    ("Up to 8 GB", "8"),
    ("Up to 16 GB", "16"),
    ("Up to 32 GB", "32"),
    ("Up to 64 GB", "64"),
    ("Over 64 GB", "over64"),
]
UPDATED_OPTIONS = [
    ("Any time", "all"),
    ("Last 30 days", "30"),
    ("Last 90 days", "90"),
    ("Last year", "365"),
]

MIRROR_STYLE = "bold green"
LOCAL_STYLE = "bold cyan"
SELECTED_STYLE = "bold yellow"


def format_bytes(value: int | None) -> str:
    if value is None:
        return "-"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1000
    return f"{value} B"


def _format_disk_usage(total: int | None, used: int | None, free: int | None) -> str:
    if total is None or free is None:
        return "unavailable"
    used = used if used is not None else max(0, total - free)
    percent = (used / total * 100) if total else 0
    return (
        f"{format_bytes(used)} used / {format_bytes(total)} "
        f"({percent:.0f}%) · {format_bytes(free)} available"
    )


def _entry_ref(entry: MirrorModel) -> ModelRef:
    return ModelRef(
        host=entry.registry,
        namespace=entry.namespace,
        model=entry.name,
        tag=entry.tag,
        digest=entry.digest,
    )


@dataclass(frozen=True, slots=True)
class ModelNodeData:
    """Data attached to a model-family tree node."""

    name: str


@dataclass(frozen=True, slots=True)
class TagNodeData:
    """Data attached to a tag leaf in the model tree."""

    model: str
    tag: ModelTag


class MirrorTree(Tree[object]):
    """Tree with vim-like selection keys used by the mirror browser."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("space", "select_node", "Select"),
        Binding("enter", "open_node", "Expand/Mirror"),
        Binding("right", "expand_node", "Expand"),
        Binding("left", "collapse_node", "Collapse"),
        *Tree.BINDINGS,
    ]

    def action_select_node(self) -> None:
        app = self.app
        if isinstance(app, MirrorApp):
            app.action_toggle_select()

    def action_open_node(self) -> None:
        node = self.cursor_node
        if node is None:
            return
        if isinstance(node.data, ModelNodeData):
            node.toggle()
        elif isinstance(node.data, TagNodeData):
            app = self.app
            if isinstance(app, MirrorApp):
                app._toggle_tag_selection(node.data)

    def action_expand_node(self) -> None:
        node = self.cursor_node
        if node is not None and node.allow_expand:
            node.expand()

    def action_collapse_node(self) -> None:
        node = self.cursor_node
        if node is None:
            return
        if node.allow_expand and node.is_expanded:
            node.collapse()
        elif node.parent is not None:
            self.move_cursor(node.parent)


class ConfirmScreen(ModalScreen[bool]):
    """Small yes/no confirmation dialog."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("y", "yes", "Yes"),
        Binding("n", "no", "No"),
        Binding("escape", "no", "No"),
    ]

    def __init__(self, title: str, message: str) -> None:
        super().__init__()
        self.dialog_title = title
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-dialog"):
            yield Static(self.dialog_title, id="confirm-title")
            yield Static(self.message, id="confirm-message")
            with Horizontal(id="confirm-buttons"):
                yield Button("Yes", id="yes", variant="error")
                yield Button("No", id="no", variant="primary")

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class PathPromptScreen(ModalScreen[Path | None]):
    """Prompt for a filesystem path."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("escape", "cancel", "Cancel")
    ]

    def __init__(self, title: str, prompt: str, default: Path | None = None) -> None:
        super().__init__()
        self.dialog_title = title
        self.prompt = prompt
        self.default = default

    def compose(self) -> ComposeResult:
        with Vertical(id="prompt-dialog"):
            yield Static(self.dialog_title, id="prompt-title")
            yield Static(self.prompt, id="prompt-label")
            yield Input(
                value=str(self.default) if self.default is not None else "",
                placeholder="/path/to/ollama-mirror-backup.tar",
                id="prompt-input",
            )
            yield Static("", id="prompt-error")
            with Horizontal(id="prompt-buttons"):
                yield Button("OK", id="ok", variant="primary")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#prompt-input", Input).focus()

    def _submit(self) -> None:
        value = self.query_one("#prompt-input", Input).value.strip()
        if not value:
            self.query_one("#prompt-error", Static).update("A path is required")
            return
        self.dismiss(Path(value).expanduser())

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok":
            self._submit()
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class MirrorApp(App[None]):
    TITLE = "Ollama Mirror"
    SUB_TITLE = "Open model library mirror and offline restore"
    CSS = """
    Screen { layout: vertical; }
    #filters { height: auto; padding: 0 1; }
    #filters Input { width: 1fr; }
    #filters Select { width: 24; margin-left: 1; }
    #models { height: 1fr; }
    #storage-row { height: auto; min-height: 1; padding: 0 1; }
    #storage, #ollama-storage, #legend, #selection { width: 1fr; }
    #storage, #ollama-storage { color: $text-muted; }
    #legend { color: $text-muted; }
    #selection { color: $text; }
    #progress-row { height: 3; padding: 0 1; align: left middle; }
    #status { width: 1fr; }
    #progress { width: 40; }
    #log { height: 8; border-top: solid $primary; }
    #confirm-dialog { width: 70%; height: auto; max-height: 80%; background: $surface; border: thick $warning; padding: 1; }
    #confirm-title { text-style: bold; height: auto; }
    #confirm-message { height: auto; margin: 1 0; }
    #confirm-buttons { height: auto; }
    #confirm-buttons Button { margin-right: 1; }
    #prompt-dialog { width: 70%; height: auto; max-height: 80%; background: $surface; border: thick $primary; padding: 1; }
    #prompt-title { text-style: bold; height: auto; }
    #prompt-label { height: auto; margin-top: 1; }
    #prompt-error { color: $error; height: auto; }
    #prompt-buttons { height: auto; margin-top: 1; }
    #prompt-buttons Button { margin-right: 1; }
    """
    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("c", "config", "Config"),
        Binding("/", "focus_search", "Search"),
        Binding("space", "toggle_select", "Select"),
        Binding("a", "select_all", "Select all"),
        Binding("l", "select_local", "Ollama models"),
        Binding("C", "toggle_cloud", "Cloud"),
        Binding("m", "pull", "Mirror"),
        Binding("P", "mirror_all_tags", "All tags"),
        Binding("i", "import_models", "Import to Ollama"),
        Binding("d", "delete", "Delete"),
        Binding("escape", "clear_selection", "Clear"),
    ]

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        yield SystemCommand(
            "Backup mirror",
            "Write a portable backup archive of the mirror",
            self.action_backup,
        )
        yield SystemCommand(
            "Restore mirror",
            "Restore models from a portable backup archive",
            self.action_restore,
        )
        yield SystemCommand(
            "Mirror all tags",
            "Mirror every tag for the selected model families",
            self.action_mirror_all_tags,
        )
        yield SystemCommand(
            "Toggle cloud tags",
            "Show or hide Ollama cloud-tagged models",
            self.action_toggle_cloud,
        )

    def __init__(self, settings: Settings | None = None) -> None:
        super().__init__()
        self.settings = settings or get_settings()
        self.service = MirrorService(self.settings)
        self.show_cloud = self.settings.include_cloud
        self.catalog: list[CatalogModel] = []
        self.mirrored: list[MirrorModel] = []
        self.local: list[LocalModel] = []
        self.view_models: list[CatalogModel] = []
        self.selected: set[str] = set()
        self.selected_tags: set[str] = set()
        self.current_model: str | None = None
        self.busy = False
        self._progress_tasks: dict[str, list[int]] = {}
        self.storage_stats: MirrorStats | None = None
        self.tags_by_model: dict[str, list[ModelTag]] = {}
        self.tag_by_name: dict[str, ModelTag] = {}
        self.loading_tags: set[str] = set()
        self.tag_errors: dict[str, str] = {}
        self.expanded_models: set[str] = set()
        self.model_nodes: dict[str, TreeNode[object]] = {}
        self._rendering_tree = False
        self._reload_expanded_tags = False
        self.tag_nodes: dict[str, TreeNode[object]] = {}
        self.mirrored_by_model: dict[str, list[MirrorModel]] = {}
        self.local_by_model: dict[str, dict[str, str]] = {}
        self.mirrored_tag_names: set[str] = set()
        self.local_tag_names: set[str] = set()

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="filters"):
            yield Input(placeholder="Filter name or description…", id="search")
            yield Select(CAPABILITY_OPTIONS, value="all", id="capability", allow_blank=False)
            yield Select(SIZE_OPTIONS, value="all", id="size", allow_blank=False)
            yield Select(UPDATED_OPTIONS, value="all", id="updated", allow_blank=False)
        yield MirrorTree("Models", id="models")
        with Vertical(id="storage-row"):
            yield Static("Mirror disk: …", id="storage")
            yield Static("Ollama disk: …", id="ollama-storage")
            yield Static(self._legend(), id="legend")
            yield Static("No selection", id="selection")
        with Horizontal(id="progress-row"):
            yield Static("Ready", id="status")
            yield ProgressBar(id="progress", total=1, show_eta=False)
        yield RichLog(id="log", max_lines=300, markup=True)
        yield Footer()

    def on_mount(self) -> None:
        tree = self.query_one("#models", MirrorTree)
        tree.show_root = False
        tree.root.expand()
        self.refresh_data()

    # ------------------------------------------------------------------ data
    @work(exclusive=True, group="refresh")
    async def refresh_data(self) -> None:
        await self._load_data()

    async def _load_data(self) -> None:
        self._set_status("Loading catalog…")
        try:
            self.catalog = await self.service.catalog.get_models()
            self.mirrored = await self.service.mirror_models()
            self.storage_stats = await self.service.mirror_stats()
            self._update_storage()
            try:
                self.local = await self.service.daemon_models()
            except Exception as exc:
                self.local = []
                self._write_log(f"[yellow]Ollama daemon unavailable:[/] {exc}")
            self._rebuild_status_maps()
            self._apply_filters()
            self._set_status(
                f"{len(self.catalog)} models · {len(self.mirrored)} mirrored · "
                f"{len(self.local)} local"
            )
        except Exception as exc:
            self._set_status("Failed to load catalog")
            self._write_log(f"[red]Catalog error:[/] {exc}")
            self.notify(str(exc), title="Catalog error", severity="error")

    def _rebuild_status_maps(self) -> None:
        self.mirrored_by_model = {}
        self.local_by_model = {}
        self.mirrored_tag_names = set()
        self.local_tag_names = set()
        for entry in self.mirrored:
            self.mirrored_by_model.setdefault(entry.name, []).append(entry)
            self.mirrored_tag_names.add(entry.display_name)
        for local in self.local:
            base, separator, tag = local.name.rpartition(":")
            if not separator:
                base, tag = local.name, "latest"
            base = base.removeprefix("library/")
            full_name = f"{base}:{tag}"
            self.local_by_model.setdefault(base, {})[full_name] = tag
            self.local_tag_names.add(full_name)

    def _update_storage(self) -> None:
        stats = self.storage_stats
        if stats is None:
            return
        mirrored = (
            f"{format_bytes(stats.used_by_mirror_bytes)} "
            f"({stats.model_count} models, {stats.blob_count} blobs)"
        )
        mirror_disk = _format_disk_usage(
            stats.total_disk_bytes, stats.used_disk_bytes, stats.free_bytes
        )
        self.query_one("#storage", Static).update(
            f"Mirror disk: {mirror_disk} · Mirrored models: {mirrored}"
        )
        if stats.ollama_disk_total_bytes is not None and stats.ollama_disk_free_bytes is not None:
            ollama_disk = _format_disk_usage(
                stats.ollama_disk_total_bytes,
                stats.ollama_disk_used_bytes,
                stats.ollama_disk_free_bytes,
            )
            location = f" ({stats.ollama_models_dir})" if stats.ollama_models_dir else ""
            ollama_text = f"Ollama disk{location}: {ollama_disk}"
        elif stats.ollama_models_dir:
            ollama_text = f"Ollama disk: unavailable ({stats.ollama_models_dir})"
        else:
            ollama_text = (
                "Ollama disk: unknown (set ollama_models_dir or OLLAMA_MODELS)"
            )
        self.query_one("#ollama-storage", Static).update(ollama_text)

    # -------------------------------------------------------------- tree view
    def _legend(self) -> Text:
        text = Text("Legend: ")
        text.append("✓ mirrored", style="green")
        text.append(" · ")
        text.append("✓ in Ollama", style="cyan")
        text.append(" · ")
        text.append("● selected", style="yellow")
        text.append(" · ")
        text.append(f"cloud {'shown' if self.show_cloud else 'hidden'} (C)", style="dim")
        return text

    def _model_label(self, model: CatalogModel) -> Text:
        mirrored_entries = self.mirrored_by_model.get(model.name, [])
        local_tags = self.local_by_model.get(model.name, {})
        if not self.show_cloud:
            mirrored_entries = [
                entry for entry in mirrored_entries if not is_cloud_tag_name(entry.tag)
            ]
            local_tags = {
                full: short
                for full, short in local_tags.items()
                if not is_cloud_tag_name(short)
            }
        text = Text()
        text.append("● " if model.name in self.selected else "  ", style=SELECTED_STYLE)
        text.append("✓ " if mirrored_entries else "  ", style=MIRROR_STYLE)
        text.append("✓ " if local_tags else "  ", style=LOCAL_STYLE)
        if mirrored_entries:
            name_style = "bold green"
        elif local_tags:
            name_style = "bold cyan"
        else:
            name_style = "bold"
        text.append(model.name, style=name_style)

        details: list[str] = []
        if model.capabilities:
            details.append(", ".join(model.capabilities))
        if model.parameter_sizes:
            details.append(", ".join(model.parameter_sizes))
        size_range = model.size_range_bytes
        if size_range:
            low, high = size_range
            details.append(
                format_bytes(low)
                if low == high
                else f"{format_bytes(low)}-{format_bytes(high)}"
            )
        updated = model.updated_text or (
            model.updated_at.date().isoformat() if model.updated_at else None
        )
        if updated:
            details.append(updated)
        if details:
            text.append("  " + " · ".join(details), style="dim")
        if mirrored_entries:
            tags = ", ".join(sorted({entry.tag for entry in mirrored_entries}))
            text.append(f"  [mirror: {tags}]", style="green")
        if local_tags:
            tags = ", ".join(sorted(set(local_tags.values())))
            text.append(f"  [ollama: {tags}]", style="cyan")
        return text

    def _tag_label(self, tag: ModelTag, *, mirrored: bool, local: bool) -> Text:
        text = Text()
        text.append("● " if tag.name in self.selected_tags else "  ", style=SELECTED_STYLE)
        text.append("✓ " if mirrored else "  ", style=MIRROR_STYLE)
        text.append("✓ " if local else "  ", style=LOCAL_STYLE)
        if mirrored:
            tag_style = "green"
        elif local:
            tag_style = "cyan"
        else:
            tag_style = ""
        text.append(tag.tag, style=tag_style)
        details: list[str] = []
        size = tag.size_display or format_bytes(tag.size_bytes)
        if size != "-":
            details.append(size)
        if tag.context_display:
            details.append(tag.context_display)
        if tag.quantization:
            details.append(tag.quantization)
        if tag.updated_text:
            details.append(tag.updated_text)
        if details:
            text.append("  " + " · ".join(details), style="dim")
        return text

    def _known_tags(self, model_name: str) -> dict[str, tuple[str, bool, bool]]:
        """Return full tag name -> (short tag, mirrored, local) for known tags."""
        known: dict[str, tuple[str, bool, bool]] = {}
        for entry in self.mirrored_by_model.get(model_name, []):
            known[entry.display_name] = (entry.tag, True, False)
            self.tag_by_name.setdefault(
                entry.display_name,
                ModelTag(
                    name=entry.display_name,
                    model=model_name,
                    tag=entry.tag,
                    size_bytes=entry.size_bytes or None,
                    size_display=format_bytes(entry.size_bytes),
                ),
            )
        for full_name, short in self.local_by_model.get(model_name, {}).items():
            if full_name in known:
                old_short, mirrored, _ = known[full_name]
                known[full_name] = (old_short, mirrored, True)
            else:
                known[full_name] = (short, False, True)
        return known

    def _add_tag_children(self, node: TreeNode[object], model: CatalogModel) -> None:
        known = self._known_tags(model.name)
        catalog_tags = self.tags_by_model.get(model.name)
        entries: list[tuple[ModelTag, bool, bool]] = []
        seen: set[str] = set()
        if catalog_tags is not None:
            for tag in catalog_tags:
                entries.append(
                    (
                        tag,
                        tag.name in self.mirrored_tag_names,
                        tag.name in self.local_tag_names,
                    )
                )
                seen.add(tag.name)
        for full_name, (short, mirrored, local) in known.items():
            if full_name in seen:
                continue
            tag = self.tag_by_name.get(full_name) or ModelTag(
                name=full_name, model=model.name, tag=short
            )
            self.tag_by_name[full_name] = tag
            entries.append((tag, mirrored, local))
            seen.add(full_name)
        if not self.show_cloud:
            entries = [entry for entry in entries if not entry[0].is_cloud]
        if catalog_tags is None:
            entries.sort(key=lambda item: (not item[1], not item[2], item[0].tag))

        for tag, mirrored, local in entries:
            self.tag_by_name[tag.name] = tag
            child = node.add_leaf(
                self._tag_label(tag, mirrored=mirrored, local=local),
                data=TagNodeData(model=model.name, tag=tag),
            )
            self.tag_nodes[tag.name] = child

        if catalog_tags is None:
            if model.name in self.loading_tags:
                message = "Loading tags…"
            elif model.name in self.tag_errors:
                message = f"Failed to load tags (expand to retry): {self.tag_errors[model.name]}"
            else:
                message = "Expand to load all tags"
            node.add_leaf(Text(message, style="dim italic"))
        elif not entries:
            node.add_leaf(Text("No tags found", style="dim italic"))

    def _model_is_cloud_only(self, model_name: str) -> bool:
        if self.show_cloud:
            return False
        tags = self.tags_by_model.get(model_name)
        if tags:
            return all(tag.is_cloud for tag in tags)
        known = self._known_tags(model_name)
        if known:
            return all(is_cloud_tag_name(short) for short, _, _ in known.values())
        return False

    def _prune_hidden_selection(self) -> None:
        """Drop selections that are hidden because they are cloud-only."""
        if self.show_cloud:
            return
        self.selected_tags = {
            name for name in self.selected_tags if not is_cloud_tag_name(name)
        }
        self.selected = {
            name for name in self.selected if not self._model_is_cloud_only(name)
        }

    def _render_tree(self) -> None:
        tree = self.query_one("#models", MirrorTree)
        tree.clear()
        self.model_nodes.clear()
        self.tag_nodes.clear()
        mirrored_names = set(self.mirrored_by_model)
        local_names = set(self.local_by_model)

        def sort_key(model: CatalogModel) -> tuple[int, str]:
            if model.name in mirrored_names:
                rank = 0
            elif model.name in local_names:
                rank = 1
            else:
                rank = 2
            return rank, model.name.casefold()

        models = [
            model
            for model in sorted(self.view_models, key=sort_key)
            if not self._model_is_cloud_only(model.name)
        ]
        self._rendering_tree = True
        try:
            for model in models:
                node = tree.root.add(self._model_label(model), data=ModelNodeData(model.name))
                self.model_nodes[model.name] = node
                self._add_tag_children(node, model)
                if model.name in self.expanded_models:
                    node.expand()
            tree.root.expand()
        finally:
            self._rendering_tree = False
        if self._reload_expanded_tags:
            self._reload_expanded_tags = False
            for name in self.expanded_models:
                if name not in self.tags_by_model and name not in self.loading_tags:
                    self.load_tags_for(name)

        visible = {model.name for model in models}
        if self.current_model not in visible:
            self.current_model = models[0].name if models else None
        if self.current_model and self.current_model in self.model_nodes:
            tree.move_cursor(self.model_nodes[self.current_model])
        self._update_selection_summary()

    def _refresh_model_node(self, model_name: str) -> None:
        node = self.model_nodes.get(model_name)
        if node is None:
            return
        model = next((item for item in self.view_models if item.name == model_name), None)
        if model is None:
            return
        node.set_label(self._model_label(model))
        for child in list(node.children):
            if isinstance(child.data, TagNodeData):
                self.tag_nodes.pop(child.data.tag.name, None)
            child.remove()
        self._add_tag_children(node, model)
        if model_name in self.expanded_models:
            node.expand()

    def _refresh_tag_node(self, data: TagNodeData) -> None:
        node = self.tag_nodes.get(data.tag.name)
        if node is not None:
            node.set_label(
                self._tag_label(
                    data.tag,
                    mirrored=data.tag.name in self.mirrored_tag_names,
                    local=data.tag.name in self.local_tag_names,
                )
            )

    @work(group="tag-loading")
    async def load_tags_for(self, model_name: str) -> None:
        if model_name in self.tags_by_model or model_name in self.loading_tags:
            return
        self.loading_tags.add(model_name)
        self._refresh_model_node(model_name)
        try:
            tags = await self.service.catalog_tags(model_name)
            self.tags_by_model[model_name] = tags
            self.tag_errors.pop(model_name, None)
        except Exception as exc:
            self.tag_errors[model_name] = str(exc)
            self._write_log(f"[red]Failed to load tags for {model_name}:[/] {exc}")
        finally:
            self.loading_tags.discard(model_name)
            if not self.show_cloud and self._model_is_cloud_only(model_name):
                self._prune_hidden_selection()
                self._render_tree()
            else:
                self._refresh_model_node(model_name)

    # --------------------------------------------------------------- filtering
    def _apply_filters(self) -> None:
        search = self.query_one("#search", Input).value.strip()
        capability = str(self.query_one("#capability", Select).value)
        size_option = str(self.query_one("#size", Select).value)
        updated_option = str(self.query_one("#updated", Select).value)

        query = ModelQuery(
            text=search or None, sort_by="name", include_cloud=self.show_cloud
        )
        if capability != "all":
            query.capabilities = [capability]
        if size_option == "over64":
            query.min_size_bytes = 64_000_000_000
        elif size_option != "all":
            query.max_size_bytes = int(size_option) * 1_000_000_000
        if updated_option != "all":
            query.updated_after = utcnow() - timedelta(days=int(updated_option))

        self.view_models = self.service.catalog.filter_models(
            self.catalog, query, self.mirrored, self.local
        )
        self._render_tree()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "search":
            self._apply_filters()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id in {"capability", "size", "updated"}:
            self._apply_filters()

    # ------------------------------------------------------------- tree events
    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted) -> None:
        if isinstance(event.node.data, ModelNodeData):
            self.current_model = event.node.data.name
        elif isinstance(event.node.data, TagNodeData):
            self.current_model = event.node.data.model

    def on_tree_node_expanded(self, event: Tree.NodeExpanded) -> None:
        if isinstance(event.node.data, ModelNodeData):
            name = event.node.data.name
            self.expanded_models.add(name)
            if self._rendering_tree:
                return
            if name not in self.tags_by_model:
                self.load_tags_for(name)

    def on_tree_node_collapsed(self, event: Tree.NodeCollapsed) -> None:
        if isinstance(event.node.data, ModelNodeData):
            self.expanded_models.discard(event.node.data.name)

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        if isinstance(event.node.data, ModelNodeData):
            event.node.toggle()
        elif isinstance(event.node.data, TagNodeData):
            self._toggle_tag_selection(event.node.data)

    # ---------------------------------------------------------------- actions
    def action_backup(self) -> None:
        default = Path.cwd() / f"ollama-mirror-backup-{utcnow():%Y%m%d-%H%M%S}.tar"
        self.push_screen(
            PathPromptScreen("Backup mirror", "Archive path:", default),
            self._on_backup_path,
        )

    def _on_backup_path(self, path: Path | None) -> None:
        if path is not None:
            self.run_backup(path)

    def action_restore(self) -> None:
        self.push_screen(
            PathPromptScreen("Restore mirror", "Backup archive to restore:"),
            self._on_restore_path,
        )

    def _on_restore_path(self, path: Path | None) -> None:
        if path is not None:
            self.run_restore(path)

    def action_toggle_cloud(self) -> None:
        self.show_cloud = not self.show_cloud
        if not self.show_cloud:
            self._prune_hidden_selection()
        self.query_one("#legend", Static).update(self._legend())
        self._render_tree()
        self.notify(f"Cloud tags {'shown' if self.show_cloud else 'hidden'}")

    def action_refresh(self) -> None:
        self.tags_by_model.clear()
        self.tag_by_name.clear()
        self.tag_errors.clear()
        self._reload_expanded_tags = True
        self.refresh_data()

    def action_config(self) -> None:
        self.push_screen(ConfigScreen(self.settings), self._on_config_saved)

    def _on_config_saved(self, saved: bool | None) -> None:
        if not saved:
            return
        reset_settings_cache()
        try:
            self.settings = get_settings()
        except Exception as exc:
            self._write_log(f"[red]Could not reload configuration:[/] {exc}")
            self.notify(str(exc), title="Configuration reload failed", severity="error")
            return
        self.service = MirrorService(self.settings)
        self.show_cloud = self.settings.include_cloud
        self.query_one("#legend", Static).update(self._legend())
        self._write_log("[green]Configuration saved and applied[/]")
        self.notify("Configuration saved; API settings apply on next serve")
        self.refresh_data()

    def action_focus_search(self) -> None:
        self.query_one("#search", Input).focus()

    def _cursor_data(self) -> object | None:
        tree = self.query_one("#models", MirrorTree)
        return tree.cursor_node.data if tree.cursor_node is not None else None

    def _toggle_tag_selection(self, data: TagNodeData) -> None:
        if data.tag.name in self.selected_tags:
            self.selected_tags.remove(data.tag.name)
        else:
            self.selected_tags.add(data.tag.name)
        self._refresh_tag_node(data)
        self._update_selection_summary()

    def action_toggle_select(self) -> None:
        data = self._cursor_data()
        if isinstance(data, ModelNodeData):
            if data.name in self.selected:
                self.selected.remove(data.name)
            else:
                self.selected.add(data.name)
            self._refresh_model_node(data.name)
        elif isinstance(data, TagNodeData):
            self._toggle_tag_selection(data)
        self._update_selection_summary()

    def action_select_all(self) -> None:
        names = {model.name for model in self.view_models}
        if names <= self.selected:
            self.selected -= names
        else:
            self.selected |= names
        self._render_tree()

    def action_select_local(self) -> None:
        """Select all catalog model families installed in the Ollama daemon."""
        catalog_names = {model.name for model in self.catalog}
        local_names = {
            name
            for name in set(self.local_by_model) & catalog_names
            if not self._model_is_cloud_only(name)
        }
        if not local_names:
            self.notify(
                "No Ollama-installed models found in the catalog",
                severity="warning",
            )
            return
        if local_names <= self.selected:
            self.selected -= local_names
            message = f"Deselected {len(local_names)} Ollama model(s)"
        else:
            self.selected |= local_names
            message = f"Selected {len(local_names)} model(s) installed in Ollama"
        self._render_tree()
        self.notify(message)

    def action_clear_selection(self) -> None:
        self.selected.clear()
        self.selected_tags.clear()
        self._render_tree()

    def _model_targets(self) -> list[str]:
        targets = set(self.selected)
        for tag_name in self.selected_tags:
            tag = self.tag_by_name.get(tag_name)
            if tag is not None:
                targets.add(tag.model)
            else:
                targets.add(tag_name.rsplit(":", 1)[0])
        if targets:
            return sorted(targets)
        data = self._cursor_data()
        if isinstance(data, ModelNodeData):
            return [data.name]
        if isinstance(data, TagNodeData):
            return [data.model]
        return [self.current_model] if self.current_model else []

    def _mirrored_refs_for_action(self) -> list[ModelRef]:
        if self.selected_tags:
            return [
                _entry_ref(entry)
                for entry in self.mirrored
                if entry.display_name in self.selected_tags
            ]
        data = self._cursor_data()
        if isinstance(data, TagNodeData) and not self.selected:
            return [
                _entry_ref(entry)
                for entry in self.mirrored
                if entry.display_name == data.tag.name
            ]
        targets = self._model_targets()
        return [_entry_ref(entry) for entry in self.mirrored if entry.name in targets]

    def _update_selection_summary(self) -> None:
        parts: list[str] = []
        if self.selected:
            parts.append(f"{len(self.selected)} model(s)")
        if self.selected_tags:
            total = 0
            unknown = 0
            for name in self.selected_tags:
                tag = self.tag_by_name.get(name)
                if tag is None or not tag.size_bytes:
                    unknown += 1
                else:
                    total += tag.size_bytes
            tag_text = f"{len(self.selected_tags)} tag(s)"
            if total:
                tag_text += f" · {format_bytes(total)}"
            if unknown:
                tag_text += f" · {unknown} size(s) unknown"
            parts.append(tag_text)
        self.query_one("#selection", Static).update(
            "Selected: " + ", ".join(parts) if parts else "No selection"
        )

    def action_pull(self) -> None:
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        if self.selected_tags:
            self.request_mirror(sorted(self.selected_tags))
            return
        data = self._cursor_data()
        if isinstance(data, TagNodeData) and not self.selected:
            self.request_mirror([data.tag.name])
            return
        models = self._model_targets()
        if models:
            self.request_mirror(
                [f"{name}:latest" for name in models], model_names=models
            )

    def _tag_for_name(self, name: str) -> ModelTag | None:
        tag = self.tag_by_name.get(name)
        if tag is not None:
            return tag
        model_name = name.rsplit(":", 1)[0]
        for candidate in self.tags_by_model.get(model_name, []):
            if candidate.name == name:
                self.tag_by_name[name] = candidate
                return candidate
        return None

    @work(exclusive=True, group="mirror-prepare")
    async def request_mirror(
        self, tag_names: list[str], model_names: list[str] | None = None
    ) -> None:
        """Resolve sizes for the requested tags and ask before downloading."""
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        if not tag_names:
            return
        self.busy = True
        try:
            models = set(model_names or [])
            for name in tag_names:
                tag = self._tag_for_name(name)
                models.add(tag.model if tag is not None else name.rsplit(":", 1)[0])
            for model in sorted(models):
                if model in self.tags_by_model:
                    continue
                self._set_status(f"Loading tag sizes for {model}…")
                try:
                    tags = await self.service.catalog_tags(model)
                    self.tags_by_model[model] = tags
                    for tag in tags:
                        self.tag_by_name[tag.name] = tag
                    self._refresh_model_node(model)
                except Exception as exc:
                    self._write_log(
                        f"[yellow]Could not load tag sizes for {model}:[/] {exc}"
                    )
            total_bytes = 0
            unknown = 0
            for name in tag_names:
                tag = self._tag_for_name(name)
                if tag is None or not tag.size_bytes:
                    unknown += 1
                else:
                    total_bytes += tag.size_bytes
            size_text = format_bytes(total_bytes) if total_bytes else "unknown"
            if unknown:
                size_text += f" · {unknown} tag(s) with unknown size"
            self._show_mirror_confirmation(
                tag_names,
                model_count=len(models),
                size_text=size_text,
                title="Mirror models?",
            )
        finally:
            self.busy = False

    def _show_mirror_confirmation(
        self, tag_names: list[str], model_count: int, size_text: str, title: str
    ) -> None:
        message = (
            f"{len(tag_names)} tag(s) across {model_count} model(s) will be downloaded.\n"
            f"Estimated size: {size_text}\n\n"
            "Proceed?"
        )
        self.push_screen(
            ConfirmScreen(title, message),
            lambda confirmed: self._mirror_confirmed(confirmed, tag_names),
        )

    def _is_hidden_cloud_tag(self, name: str) -> bool:
        if is_cloud_tag_name(name):
            return True
        tag = self.tag_by_name.get(name)
        return bool(tag is not None and tag.is_cloud)

    def action_mirror_all_tags(self) -> None:
        self.mirror_all_tags()

    @work(exclusive=True, group="tag-fetch")
    async def mirror_all_tags(self) -> None:
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        targets = self._model_targets()
        if not targets:
            return
        self.busy = True
        try:
            all_tags: list[str] = []
            total_bytes = 0
            unknown_sizes = 0
            models_with_tags = 0
            for index, name in enumerate(targets, start=1):
                self._set_status(f"Loading tags for {name} ({index}/{len(targets)})…")
                tags = await self.service.catalog_tags(name)
                self.tags_by_model.setdefault(name, tags)
                for tag in tags:
                    self.tag_by_name.setdefault(tag.name, tag)
                self._refresh_model_node(name)
                if not self.show_cloud:
                    tags = [tag for tag in tags if not tag.is_cloud]
                if not tags:
                    continue
                models_with_tags += 1
                all_tags.extend(tag.name for tag in tags)
                total_bytes += sum(tag.size_bytes or 0 for tag in tags)
                unknown_sizes += sum(1 for tag in tags if not tag.size_bytes)
            all_tags = list(dict.fromkeys(all_tags))
            if not all_tags:
                self.notify("No tags found for the selected model(s)", severity="warning")
                return
            if unknown_sizes and total_bytes:
                size_text = f"~{format_bytes(total_bytes)} + {unknown_sizes} unknown size(s)"
            elif unknown_sizes:
                size_text = f"unknown ({unknown_sizes} tag(s) without size metadata)"
            else:
                size_text = format_bytes(total_bytes)
            self._show_mirror_confirmation(
                all_tags,
                model_count=models_with_tags,
                size_text=size_text,
                title="Mirror all tags?",
            )
        except Exception as exc:
            self._write_log(f"[red]Failed to load tags:[/] {exc}")
            self.notify(str(exc), title="Mirror all tags failed", severity="error")
        finally:
            self.busy = False

    def _mirror_confirmed(self, confirmed: bool | None, tag_names: list[str]) -> None:
        if confirmed:
            self.run_mirror(tag_names)

    def action_delete(self) -> None:
        refs = self._mirrored_refs_for_action()
        if not refs:
            self.notify("No mirrored tags for the selected model(s)", severity="warning")
            return
        self._on_delete_refs(refs)

    def _on_delete_refs(self, refs: list[ModelRef]) -> None:
        names = [ref.display_name for ref in refs]
        preview = ", ".join(names[:5])
        if len(names) > 5:
            preview += f", … (+{len(names) - 5} more)"
        message = (
            f"Remove {len(refs)} mirrored tag(s) from the mirror?\n\n{preview}\n\n"
            "This does not delete models from the Ollama daemon."
        )
        self.push_screen(
            ConfirmScreen("Delete from mirror?", message),
            lambda confirmed: self._delete_confirmed(confirmed, refs),
        )

    def _delete_confirmed(self, confirmed: bool | None, refs: list[ModelRef]) -> None:
        if confirmed:
            self.run_remove(refs)

    def action_import_models(self) -> None:
        refs = self._mirrored_refs_for_action()
        if not refs:
            self.notify("No mirrored tags for the selected model(s)", severity="warning")
            return
        self.run_import(refs)

    def _target_models(self) -> list[str]:
        if self.selected:
            return sorted(self.selected)
        return [self.current_model] if self.current_model else []

    # ---------------------------------------------------------------- workers
    @work(exclusive=True, group="operation")
    async def run_mirror(self, names: list[str]) -> None:
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        if not self.show_cloud:
            visible_names = [name for name in names if not self._is_hidden_cloud_tag(name)]
            if not visible_names:
                self.notify(
                    "Cloud tags are hidden. Press C to show them.",
                    severity="warning",
                )
                return
            names = visible_names
        self.busy = True
        try:
            refs = parse_refs(names, self.settings)
            self._write_log(f"Mirroring {', '.join(ref.display_name for ref in refs)}")
            result = await self.service.pull_to_mirror(refs, progress=self._on_progress)
            self._write_log(f"[green]Mirrored {len(result)} model(s)[/]")
            await self._load_data()
        except Exception as exc:
            self._write_log(f"[red]Mirror failed:[/] {exc}")
            self.notify(str(exc), title="Mirror failed", severity="error")
        finally:
            self.busy = False
            self._reset_progress()

    @work(exclusive=True, group="operation")
    async def run_import(self, refs: list[ModelRef]) -> None:
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        self.busy = True
        try:
            self._write_log(f"Importing {', '.join(ref.display_name for ref in refs)}")
            result = await self.service.import_to_ollama(refs, progress=self._on_progress)
            failures = [item for item in result if item.status == "failed"]
            if failures:
                for item in failures:
                    self._write_log(
                        f"[red]{item.target} import failed for {item.model}:[/] {item.error}"
                    )
                self.notify(
                    f"{len(failures)} import(s) failed",
                    title="Import incomplete",
                    severity="error",
                )
            else:
                self._write_log(f"[green]Import finished:[/] {len(result)} model(s)")
            await self._load_data()
        except Exception as exc:
            self._write_log(f"[red]Import failed:[/] {exc}")
            self.notify(str(exc), title="Import failed", severity="error")
        finally:
            self.busy = False
            self._reset_progress()

    @work(exclusive=True, group="operation")
    async def run_remove(self, refs: list[ModelRef]) -> None:
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        self.busy = True
        try:
            removed = await self.service.remove_from_mirror(refs, gc=True)
            self._write_log(f"[green]Removed {len(removed)} tag(s) from the mirror[/]")
            self.notify(f"Removed {len(removed)} tag(s) from the mirror")
            await self._load_data()
        except Exception as exc:
            self._write_log(f"[red]Remove failed:[/] {exc}")
            self.notify(str(exc), title="Remove failed", severity="error")
        finally:
            self.busy = False
            self._reset_progress()

    @work(exclusive=True, group="operation")
    async def run_backup(self, output: Path) -> None:
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        self.busy = True
        try:
            result = await self.service.backup_mirror(output, progress=self._on_progress)
            self._write_log(f"[green]Backup written:[/] {result}")
            self.notify(f"Backup written: {result}")
        except Exception as exc:
            self._write_log(f"[red]Backup failed:[/] {exc}")
            self.notify(str(exc), title="Backup failed", severity="error")
        finally:
            self.busy = False
            self._reset_progress()

    @work(exclusive=True, group="operation")
    async def run_restore(self, archive: Path) -> None:
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        self.busy = True
        try:
            results = await self.service.restore_mirror(archive, progress=self._on_progress)
            self._write_log(
                f"[green]Restored {len(results)} tag(s) from {archive}[/]"
            )
            self.notify(f"Restored {len(results)} tag(s) from backup")
            await self._load_data()
        except Exception as exc:
            self._write_log(f"[red]Restore failed:[/] {exc}")
            self.notify(str(exc), title="Restore failed", severity="error")
        finally:
            self.busy = False
            self._reset_progress()

    # --------------------------------------------------------------- progress
    def _on_progress(self, event: ProgressEvent) -> None:
        if event.kind == "status":
            if event.message:
                self._set_status(event.message)
                self._write_log(event.message)
            return
        key = event.digest or event.model or event.kind
        if event.total:
            task = self._progress_tasks.setdefault(key, [0, 0])
            task[0] = min(event.completed, event.total)
            task[1] = event.total
            total = sum(item[1] for item in self._progress_tasks.values())
            completed = sum(item[0] for item in self._progress_tasks.values())
            self.query_one("#progress", ProgressBar).update(
                total=max(1, total), progress=completed
            )
        if event.message and event.completed == event.total:
            self._set_status(event.message)
            self._write_log(event.message)

    def _reset_progress(self) -> None:
        self._progress_tasks.clear()
        with suppress(NoMatches, ScreenError):
            self.query_one("#progress", ProgressBar).update(total=1, progress=0)

    def _set_status(self, message: str) -> None:
        with suppress(NoMatches, ScreenError):
            self.query_one("#status", Static).update(message)

    def _write_log(self, message: str) -> None:
        with suppress(NoMatches, ScreenError):
            self.query_one("#log", RichLog).write(message)


def run_tui(settings: Settings | None = None) -> None:
    MirrorApp(settings).run()