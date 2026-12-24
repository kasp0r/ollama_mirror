"""Modal configuration pane for the TUI."""

from __future__ import annotations

from typing import ClassVar

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, RichLog, Static

from ..config import Settings, config_file_path
from ..config_service import (
    EDITABLE_FIELDS,
    ConfigError,
    effective_values,
    env_overrides,
    validate_settings,
    write_config_data,
)


class ConfigScreen(ModalScreen[bool]):
    """Edit and validate the persistent TOML configuration."""

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        Binding("escape", "cancel", "Cancel")
    ]
    CSS = """
    ConfigScreen { align: center middle; }
    #config-dialog { width: 90%; height: 90%; background: $surface; border: thick $primary; padding: 1; }
    #config-title { text-style: bold; height: 1; }
    #config-path { color: $text-muted; height: auto; }
    #config-fields { height: 1fr; border: solid $primary; margin-top: 1; padding: 0 1; }
    .config-label { height: 1; margin-top: 1; color: $text; }
    #config-buttons { height: auto; margin-top: 1; }
    #config-buttons Button { margin-right: 1; }
    #config-log { height: 8; border-top: solid $primary; }
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.config_path = config_file_path()
        self.values = effective_values(settings)

    def compose(self) -> ComposeResult:
        with Vertical(id="config-dialog"):
            yield Static("Configuration", id="config-title")
            overrides = env_overrides()
            note = f"File: {self.config_path} · Environment variables OLLAMA_MIRROR_* override this file"
            if overrides:
                note += f"\nActive overrides: {', '.join(overrides)}"
            yield Static(note, id="config-path")
            with VerticalScroll(id="config-fields"):
                for name, label in EDITABLE_FIELDS:
                    value = self.values.get(name, "")
                    if isinstance(value, list):
                        value = ", ".join(str(item) for item in value)
                    elif isinstance(value, dict):
                        value = ", ".join(f"{key}={item}" for key, item in value.items())
                    yield Label(f"{label} ({name})", classes="config-label")
                    yield Input(value=str(value), id=f"cfg-{name}")
            with Horizontal(id="config-buttons"):
                yield Button("Validate", id="validate", variant="primary")
                yield Button("Save", id="save", variant="success")
                yield Button("Cancel", id="cancel")
            yield RichLog(id="config-log", max_lines=200, markup=True)

    def collect_values(self) -> dict[str, object]:
        values: dict[str, object] = {}
        for name, _label in EDITABLE_FIELDS:
            raw = self.query_one(f"#cfg-{name}", Input).value
            if name == "api_cors_origins":
                values[name] = [item.strip() for item in raw.split(",") if item.strip()]
            else:
                values[name] = raw
        return values

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(False)
        elif event.button.id == "validate":
            self.validate_config()
        elif event.button.id == "save":
            self.save_config()

    @work(exclusive=True, group="config-validate")
    async def validate_config(self) -> None:
        log = self.query_one("#config-log", RichLog)
        log.clear()
        log.write("Validating (schema, paths and connectivity)…")
        try:
            result = await validate_settings(
                self.collect_values(), check_network=True, path=self.config_path
            )
        except Exception as exc:
            log.clear()
            log.write(f"[red]Validation failed:[/] {exc}")
            return
        log.clear()
        for check in result.checks:
            if check.ok:
                log.write(f"[green]✓ {check.name}:[/] {check.message}")
            elif check.warning:
                log.write(f"[yellow]! {check.name}:[/] {check.message}")
            else:
                log.write(f"[red]✗ {check.name}:[/] {check.message}")
        if result.valid:
            log.write("[green]Configuration is valid[/]")
        else:
            log.write("[red]Configuration has errors[/]")

    def save_config(self) -> None:
        log = self.query_one("#config-log", RichLog)
        try:
            path = write_config_data(
                self.collect_values(), path=self.config_path, merge=False
            )
        except (ConfigError, OSError) as exc:
            log.write(f"[red]Save failed:[/] {exc}")
            return
        log.write(f"[green]Saved {path}[/]")
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)