"""Textual terminal UI for browsing, mirroring and restoring models."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import ClassVar

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Footer, Header, Input, ProgressBar, RichLog, Select, Static

from ..config import Settings, get_settings, reset_settings_cache
from ..models import (
    CatalogModel,
    LocalModel,
    MirrorModel,
    MirrorStats,
    ModelQuery,
    ModelTag,
    ProgressEvent,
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


class TagScreen(ModalScreen[list[str] | None]):
    """Modal for selecting one or more tags of a model family."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("escape", "close", "Close"),
        Binding("space", "toggle_select", "Select"),
        Binding("a", "select_all", "All"),
        Binding("p", "confirm", "Mirror"),
        Binding("d", "delete_tags", "Delete"),
    ]

    def __init__(
        self,
        service: MirrorService,
        model: str,
        on_delete: Callable[[list[ModelRef]], None] | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.model = model
        self.on_delete = on_delete
        self.tags: dict[str, ModelTag] = {}
        self.tag_order: list[str] = []
        self.selected: set[str] = set()
        self.current_tag: str | None = None
        self.mirrored_tags: set[str] = set()
        self.mirrored_refs: dict[str, list[ModelRef]] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id="tag-dialog"):
            yield Static(f"Tags for {self.model}", id="tag-title")
            yield Static(
                "Space select · a all · p/Enter mirror · d delete · Esc close",
                id="tag-help",
            )
            yield DataTable(id="tags-table", cursor_type="row")
            yield Static("Loading tags…", id="tag-summary")

    def on_mount(self) -> None:
        table = self.query_one("#tags-table", DataTable)
        table.add_column("", key="sel", width=3)
        table.add_column("Tag", key="tag")
        table.add_column("Size", key="size")
        table.add_column("Context", key="context")
        table.add_column("Quantization", key="quantization")
        table.add_column("Updated", key="updated")
        table.add_column("Mirrored", key="mirrored")
        self.load_tags()

    @work(exclusive=True, group="tags")
    async def load_tags(self) -> None:
        table = self.query_one("#tags-table", DataTable)
        try:
            tags = await self.service.catalog_tags(self.model)
        except Exception as exc:
            self.query_one("#tag-title", Static).update(f"Failed to load tags: {exc}")
            self.query_one("#tag-summary", Static).update("")
            return
        try:
            mirrored = await self.service.mirror_models()
            matching = [entry for entry in mirrored if entry.name == self.model]
            self.mirrored_tags = {entry.tag for entry in matching}
            self.mirrored_refs = {}
            for entry in matching:
                self.mirrored_refs.setdefault(entry.display_name, []).append(_entry_ref(entry))
        except Exception:
            self.mirrored_tags = set()
            self.mirrored_refs = {}
        for tag in tags:
            self.tags[tag.name] = tag
            self.tag_order.append(tag.name)
            table.add_row(
                "",
                tag.name,
                tag.size_display or format_bytes(tag.size_bytes),
                tag.context_display or "-",
                tag.quantization or "-",
                tag.updated_text or "-",
                "✓" if tag.tag in self.mirrored_tags else "",
                key=tag.name,
            )
        if not tags:
            self.query_one("#tag-title", Static).update(f"No tags found for {self.model}")
        elif self.current_tag is None:
            self.current_tag = self.tag_order[0]
        self._update_summary()

    def _update_summary(self) -> None:
        if not self.selected:
            message = "No tags selected (Enter mirrors the highlighted tag)"
        else:
            total = sum(self.tags[name].size_bytes or 0 for name in self.selected)
            unknown = sum(1 for name in self.selected if not self.tags[name].size_bytes)
            message = f"{len(self.selected)} selected · {format_bytes(total)}"
            if unknown:
                message += f" · {unknown} size(s) unknown"
        self.query_one("#tag-summary", Static).update(message)

    def _refresh_marks(self) -> None:
        table = self.query_one("#tags-table", DataTable)
        for name in self.tag_order:
            table.update_cell(name, "sel", "●" if name in self.selected else "")

    def action_toggle_select(self) -> None:
        if not self.current_tag:
            return
        if self.current_tag in self.selected:
            self.selected.remove(self.current_tag)
        else:
            self.selected.add(self.current_tag)
        self._refresh_marks()
        self._update_summary()

    def action_select_all(self) -> None:
        if self.tag_order and all(name in self.selected for name in self.tag_order):
            self.selected.clear()
        else:
            self.selected.update(self.tag_order)
        self._refresh_marks()
        self._update_summary()

    def action_confirm(self) -> None:
        if self.selected:
            self.dismiss([name for name in self.tag_order if name in self.selected])
        elif self.current_tag:
            self.dismiss([self.current_tag])

    def action_delete_tags(self) -> None:
        tag_names = (
            [name for name in self.tag_order if name in self.selected]
            if self.selected
            else ([self.current_tag] if self.current_tag else [])
        )
        refs: list[ModelRef] = []
        for name in tag_names:
            refs.extend(self.mirrored_refs.get(name, []))
        if not refs:
            self.notify("Selected tag(s) are not in the mirror", severity="warning")
            return
        if self.on_delete is not None:
            self.on_delete(refs)

    def reload(self) -> None:
        self.tags.clear()
        self.tag_order.clear()
        self.selected.clear()
        self.mirrored_tags.clear()
        self.mirrored_refs.clear()
        self.current_tag = None
        self.query_one("#tags-table", DataTable).clear()
        self.load_tags()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key.value:
            self.current_tag = str(event.row_key.value)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        if self.selected:
            self.dismiss([name for name in self.tag_order if name in self.selected])
        elif event.row_key.value:
            self.dismiss([str(event.row_key.value)])

    def action_close(self) -> None:
        self.dismiss(None)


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
    #storage { width: 1fr; color: $text-muted; }
    #progress-row { height: 3; padding: 0 1; align: left middle; }
    #status { width: 1fr; }
    #progress { width: 40; }
    #log { height: 8; border-top: solid $primary; }
    #tag-dialog { width: 80%; height: 80%; background: $surface; border: thick $primary; padding: 1; }
    #tag-title { height: 2; }
    #tag-help { height: 1; color: $text-muted; }
    #tags-table { height: 1fr; }
    #tag-summary { height: 1; margin-top: 1; }
    #confirm-dialog { width: 70%; height: auto; max-height: 80%; background: $surface; border: thick $warning; padding: 1; }
    #confirm-title { text-style: bold; height: auto; }
    #confirm-message { height: auto; margin: 1 0; }
    #confirm-buttons { height: auto; }
    #confirm-buttons Button { margin-right: 1; }
    .help { height: 1; color: $text-muted; }
    """
    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh", "Refresh"),
        Binding("c", "config", "Config"),
        Binding("/", "focus_search", "Search"),
        Binding("space", "toggle_select", "Select"),
        Binding("a", "select_all", "Select all"),
        Binding("l", "select_local", "Ollama models"),
        Binding("p", "pull", "Mirror"),
        Binding("P", "mirror_all_tags", "All tags"),
        Binding("i", "import_models", "Import"),
        Binding("d", "delete", "Delete"),
        Binding("enter", "show_tags", "Tags"),
        Binding("escape", "clear_selection", "Clear"),
    ]

    def __init__(self, settings: Settings | None = None) -> None:
        super().__init__()
        self.settings = settings or get_settings()
        self.service = MirrorService(self.settings)
        self.catalog: list[CatalogModel] = []
        self.mirrored: list[MirrorModel] = []
        self.local: list[LocalModel] = []
        self.view_models: list[CatalogModel] = []
        self.selected: set[str] = set()
        self.current_model: str | None = None
        self.busy = False
        self.storage_stats: MirrorStats | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="filters"):
            yield Input(placeholder="Filter name or description…", id="search")
            yield Select(CAPABILITY_OPTIONS, value="all", id="capability", allow_blank=False)
            yield Select(SIZE_OPTIONS, value="all", id="size", allow_blank=False)
            yield Select(UPDATED_OPTIONS, value="all", id="updated", allow_blank=False)
        yield DataTable(id="models", cursor_type="row", zebra_stripes=True)
        with Vertical(id="storage-row"):
            yield Static("Mirror disk: …", id="storage")
            yield Static("Ollama disk: …", id="ollama-storage")
        with Horizontal(id="progress-row"):
            yield Static("Ready", id="status")
            yield ProgressBar(id="progress", total=1, show_eta=False)
        yield RichLog(id="log", max_lines=300, markup=True)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#models", DataTable)
        table.add_column("", key="sel", width=3)
        table.add_column("Model", key="name", width=28)
        table.add_column("Capabilities", key="capabilities", width=24)
        table.add_column("Params", key="params", width=18)
        table.add_column("Size", key="size", width=12)
        table.add_column("Updated", key="updated", width=14)
        table.add_column("Mirror", key="mirror", width=18)
        table.add_column("Local", key="local", width=18)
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
            self._apply_filters()
            self._set_status(
                f"{len(self.catalog)} models · {len(self.mirrored)} mirrored · {len(self.local)} local"
            )
        except Exception as exc:
            self._set_status("Failed to load catalog")
            self._write_log(f"[red]Catalog error:[/] {exc}")
            self.notify(str(exc), title="Catalog error", severity="error")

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

    def _apply_filters(self) -> None:
        search = self.query_one("#search", Input).value.strip()
        capability = str(self.query_one("#capability", Select).value)
        size_option = str(self.query_one("#size", Select).value)
        updated_option = str(self.query_one("#updated", Select).value)

        query = ModelQuery(text=search or None, sort_by="name")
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
        self._render_table()

    def _render_table(self) -> None:
        table = self.query_one("#models", DataTable)
        cursor_row = table.cursor_row
        table.clear()
        mirrored_by_name: dict[str, list[str]] = {}
        for entry in self.mirrored:
            mirrored_by_name.setdefault(entry.name, []).append(entry.tag)
        local_by_name: dict[str, list[str]] = {}
        for local in self.local:
            base, _, tag = local.name.partition(":")
            local_by_name.setdefault(base, []).append(tag or "latest")

        for model in self.view_models:
            mirror_tags = sorted(mirrored_by_name.get(model.name, []))
            local_tags = sorted(local_by_name.get(model.name, []))
            size_range = model.size_range_bytes
            if size_range:
                low, high = size_range
                size = format_bytes(low) if low == high else f"{format_bytes(low)}-{format_bytes(high)}"
            else:
                size = ", ".join(model.parameter_sizes) or "-"
            table.add_row(
                "●" if model.name in self.selected else "",
                model.name,
                ", ".join(model.capabilities) or "-",
                ", ".join(model.parameter_sizes) or "-",
                size,
                model.updated_text or (model.updated_at.date().isoformat() if model.updated_at else "-"),
                ", ".join(mirror_tags) or "-",
                ", ".join(local_tags) or "-",
                key=model.name,
            )
        visible = {model.name for model in self.view_models}
        if self.current_model not in visible:
            self.current_model = self.view_models[0].name if self.view_models else None
        if table.row_count:
            table.move_cursor(row=min(cursor_row, table.row_count - 1))

    # --------------------------------------------------------------- filtering
    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "search":
            self._apply_filters()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id in {"capability", "size", "updated"}:
            self._apply_filters()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "models":
            return
        if event.row_key.value:
            self.current_model = str(event.row_key.value)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "models":
            return
        if event.row_key.value:
            self.current_model = str(event.row_key.value)
            self.action_show_tags()

    # ---------------------------------------------------------------- actions
    def action_refresh(self) -> None:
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
        self._write_log("[green]Configuration saved and applied[/]")
        self.notify("Configuration saved; API settings apply on next serve")
        self.refresh_data()

    def action_focus_search(self) -> None:
        self.query_one("#search", Input).focus()

    def action_toggle_select(self) -> None:
        if not self.current_model:
            return
        if self.current_model in self.selected:
            self.selected.remove(self.current_model)
        else:
            self.selected.add(self.current_model)
        table = self.query_one("#models", DataTable)
        if self.current_model in {model.name for model in self.view_models}:
            table.update_cell(self.current_model, "sel", "●" if self.current_model in self.selected else "")

    def action_select_all(self) -> None:
        names = {model.name for model in self.view_models}
        if names <= self.selected:
            self.selected -= names
        else:
            self.selected |= names
        self._render_table()

    def action_clear_selection(self) -> None:
        self.selected.clear()
        self._render_table()

    def action_select_local(self) -> None:
        """Select all catalog model families installed in the Ollama daemon."""
        catalog_names = {model.name for model in self.catalog}
        local_names: set[str] = set()
        for local in self.local:
            base = local.name.partition(":")[0]
            if base in catalog_names:
                local_names.add(base)
            elif base.startswith("library/"):
                short = base.removeprefix("library/")
                if short in catalog_names:
                    local_names.add(short)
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
        self._render_table()
        self.notify(message)

    def action_pull(self) -> None:
        names = self._target_models()
        if names:
            self.run_mirror(names)

    def action_mirror_all_tags(self) -> None:
        self.mirror_all_tags()

    @work(exclusive=True, group="tag-fetch")
    async def mirror_all_tags(self) -> None:
        if self.busy:
            self.notify("Another operation is running", severity="warning")
            return
        targets = self._target_models()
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
            message = (
                f"{len(all_tags)} tags across {models_with_tags} model(s)\n"
                f"Combined tag size: {size_text}\n\n"
                "This may download a large amount of data. Continue?"
            )
            self.push_screen(
                ConfirmScreen("Mirror all tags?", message),
                lambda confirmed: self._mirror_all_confirmed(confirmed, all_tags),
            )
        except Exception as exc:
            self._write_log(f"[red]Failed to load tags:[/] {exc}")
            self.notify(str(exc), title="Mirror all tags failed", severity="error")
        finally:
            self.busy = False

    def _mirror_all_confirmed(self, confirmed: bool | None, tag_names: list[str]) -> None:
        if confirmed:
            self.run_mirror(tag_names)

    def action_delete(self) -> None:
        targets = self._target_models()
        if not targets:
            return
        refs = [_entry_ref(entry) for entry in self.mirrored if entry.name in targets]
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
        targets = self._target_models()
        if not targets:
            return
        refs = [
            _entry_ref(entry) for entry in self.mirrored if entry.name in targets
        ]
        if not refs:
            self.notify("No mirrored tags for the selected model(s)", severity="warning")
            return
        self.run_import(refs)

    def action_show_tags(self) -> None:
        if self.current_model:
            self.push_screen(
                TagScreen(self.service, self.current_model, on_delete=self._on_delete_refs),
                self._on_tag_selected,
            )

    def _on_tag_selected(self, tag_names: list[str] | None) -> None:
        if tag_names:
            self.run_mirror(tag_names)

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
            self._write_log(f"[green]Import finished:[/] {result}")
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
            if isinstance(self.screen, TagScreen):
                self.screen.reload()
        except Exception as exc:
            self._write_log(f"[red]Remove failed:[/] {exc}")
            self.notify(str(exc), title="Remove failed", severity="error")
        finally:
            self.busy = False
            self._reset_progress()

    # --------------------------------------------------------------- progress
    def _on_progress(self, event: ProgressEvent) -> None:
        if event.total:
            self.query_one("#progress", ProgressBar).update(
                total=max(1, event.total), progress=min(event.completed, event.total)
            )
        if event.message and (event.kind == "status" or event.completed == event.total):
            self._set_status(event.message)
            self._write_log(event.message)

    def _reset_progress(self) -> None:
        self.query_one("#progress", ProgressBar).update(total=1, progress=0)

    def _set_status(self, message: str) -> None:
        self.query_one("#status", Static).update(message)

    def _write_log(self, message: str) -> None:
        self.query_one("#log", RichLog).write(message)


def run_tui(settings: Settings | None = None) -> None:
    MirrorApp(settings).run()