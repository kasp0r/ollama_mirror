"""Command-line interface for Ollama Mirror."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine
from datetime import timedelta
from pathlib import Path
from typing import Any, TypeVar

import typer
from rich.console import Console
from rich.progress import BarColumn, DownloadColumn, Progress, TaskID, TextColumn, TimeRemainingColumn
from rich.table import Table

from . import __version__
from .catalog import OllamaCatalog
from .config import Settings, config_file_path, get_settings
from .config_service import (
    ConfigError,
    effective_values,
    env_overrides,
    read_config_data,
    validate_settings,
    write_config_data,
)
from .models import ModelQuery, OllamaOperationResult, ProgressEvent, TransferResult, utcnow
from .references import ModelRef
from .service import MirrorService, parse_refs

app = typer.Typer(
    name="ollama-mirror",
    help="Mirror the Ollama open model library and restore models while offline.",
    no_args_is_help=True,
)
catalog_app = typer.Typer(help="Browse and cache the Ollama model catalog.", no_args_is_help=True)
mirror_app = typer.Typer(help="Manage the local mirror.", no_args_is_help=True)
daemon_app = typer.Typer(help="Interact with the Ollama daemon.", no_args_is_help=True)
config_app = typer.Typer(help="View and validate persistent configuration.", no_args_is_help=True)
webui_app = typer.Typer(help="Manage WebUI credentials and state.", no_args_is_help=True)
app.add_typer(catalog_app, name="catalog")
app.add_typer(mirror_app, name="mirror")
app.add_typer(daemon_app, name="daemon")
app.add_typer(config_app, name="config")
app.add_typer(webui_app, name="webui")

console = Console()
T = TypeVar("T")


def _run(awaitable: Coroutine[Any, Any, T]) -> T:
    try:
        return asyncio.run(awaitable)
    except KeyboardInterrupt:
        console.print("[yellow]Interrupted[/]")
        raise typer.Exit(130) from None
    except Exception as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(1) from exc


def _settings() -> Settings:
    try:
        settings = get_settings()
    except Exception as exc:
        console.print(f"[red]Invalid configuration:[/] {exc}")
        console.print(
            "Fix it with [bold]ollama-mirror config set/unset[/] or point "
            "OLLAMA_MIRROR_CONFIG_FILE at a valid file."
        )
        raise typer.Exit(1) from exc
    settings.ensure_directories()
    return settings


def _parse_refs(values: list[str], settings: Settings) -> list[ModelRef]:
    try:
        return parse_refs(values, settings)
    except ValueError as exc:
        console.print(f"[red]Invalid model reference:[/] {exc}")
        raise typer.Exit(2) from exc


def _progress_callback(progress: Progress) -> Any:
    tasks: dict[str, TaskID] = {}

    def callback(event: ProgressEvent) -> None:
        if event.kind == "status":
            if event.message:
                progress.console.print(event.message)
            return
        key = ":".join(
            part
            for part in (event.target, event.digest or event.model or event.kind)
            if part
        )
        if key not in tasks:
            target = f"{event.target} " if event.target else ""
            description = f"{event.kind} {target}{event.model or ''} {event.digest[:12] if event.digest else ''}".strip()
            tasks[key] = progress.add_task(description, total=event.total or None)
        task = tasks[key]
        if event.total:
            progress.update(task, total=event.total, completed=event.completed)
        if event.message and event.completed == event.total:
            progress.update(task, description=f"{event.kind} {event.model or ''} · {event.message}")

    return callback


def _new_progress() -> Progress:
    return Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TimeRemainingColumn(),
        console=console,
    )


def _print_ollama_results(results: list[OllamaOperationResult]) -> None:
    """Print per-target outcomes and fail the command if any target failed."""
    failed = False
    for item in results:
        if item.status == "failed":
            failed = True
            console.print(
                f"[red]{item.target} failed:[/] {item.model}: {item.error or 'unknown error'}"
            )
        else:
            console.print(f"[green]{item.target} {item.status}:[/] {item.model}")
    if failed:
        raise typer.Exit(1)


@app.callback(invoke_without_command=True)
def main_callback(version: bool = typer.Option(False, "--version", is_eager=True, help="Show version and exit.")) -> None:
    if version:
        console.print(f"ollama-mirror {__version__}")
        raise typer.Exit()


@app.command()
def status() -> None:
    """Show daemon, mirror and disk status."""
    settings = _settings()
    result = _run(MirrorService(settings).status())
    console.print_json(json.dumps(result, default=str))


@app.command()
def tui() -> None:
    """Launch the interactive terminal UI."""
    from .config import IsolatedSettings
    from .tui.app import run_tui

    try:
        settings = _settings()
    except typer.Exit:
        settings = IsolatedSettings()
        settings.ensure_directories()
        console.print(
            "[yellow]Starting with defaults so you can repair the configuration "
            "in the TUI (press c).[/]"
        )
    run_tui(settings)


@app.command()
def serve(
    host: str | None = typer.Option(None, help="Bind address (default from settings)."),
    port: int | None = typer.Option(None, help="Bind port (default from settings)."),
) -> None:
    """Run the HTTP API service."""
    import uvicorn

    from .api.app import create_app

    settings = _settings()
    uvicorn.run(
        create_app(settings),
        host=host or settings.api_host,
        port=port or settings.api_port,
        log_level=settings.log_level.lower(),
    )


# --------------------------------------------------------------------- WebUI
@webui_app.command("info")
def webui_info() -> None:
    """Show the WebUI URL and SQLite state location."""
    settings = _settings()
    console.print(f"enabled: {settings.webui_enabled}")
    console.print(f"URL: http://{settings.api_host}:{settings.api_port}/webui")
    console.print(f"database: {settings.webui_database}")
    console.print(f"session lifetime: {settings.webui_session_ttl_hours} hours")


@webui_app.command("reset-key")
def webui_reset_key() -> None:
    """Generate a replacement admin key and revoke all WebUI sessions."""
    settings = _settings()
    from .webui.state import WebUIState

    state = WebUIState(settings)
    key = state.reset_admin_key()
    console.print("[green]New WebUI admin key (shown only now):[/]")
    console.print(f"[bold]{key}[/]")
    console.print("All existing WebUI sessions have been revoked.")


# -------------------------------------------------------------------- config
@config_app.command("path")
def config_path() -> None:
    """Print the user configuration file path."""
    path = config_file_path()
    console.print(str(path))
    console.print(f"exists: {path.exists()}")


@config_app.command("show")
def config_show(
    file_only: bool = typer.Option(
        False, "--file-only", help="Show only values stored in the config file."
    ),
) -> None:
    """Show effective settings or the raw config file."""
    path = config_file_path()
    console.print(f"[bold]Config file:[/] {path}")
    try:
        if file_only:
            data = read_config_data(path)
            console.print_json(json.dumps(data, default=str))
            return
        settings = get_settings()
        console.print_json(json.dumps(effective_values(settings), default=str))
    except Exception as exc:
        console.print(f"[red]Cannot load configuration:[/] {exc}")
        raise typer.Exit(1) from exc
    overrides = env_overrides()
    if overrides:
        console.print(f"[yellow]Environment overrides:[/] {', '.join(overrides)}")


@config_app.command("set")
def config_set(
    pairs: list[str] = typer.Argument(
        ..., help="Settings as KEY=VALUE pairs, e.g. max_concurrent_downloads=4"
    ),
) -> None:
    """Set one or more values in the user config file."""
    values: dict[str, str] = {}
    for pair in pairs:
        key, separator, value = pair.partition("=")
        if not separator or not key:
            raise typer.BadParameter(f"Expected KEY=VALUE, got {pair!r}")
        values[key] = value
    try:
        path = write_config_data(values)
    except ConfigError as exc:
        console.print(f"[red]Invalid configuration:[/] {exc}")
        raise typer.Exit(1) from exc
    console.print(f"[green]Saved[/] {path}")


@config_app.command("unset")
def config_unset(
    keys: list[str] = typer.Argument(..., help="Setting names to remove."),
) -> None:
    """Remove values from the user config file."""
    path = config_file_path()
    try:
        data = read_config_data(path)
        for key in keys:
            data.pop(key, None)
        if data:
            write_config_data(data, path=path, merge=False)
        elif path.exists():
            path.unlink()
    except (ConfigError, OSError) as exc:
        console.print(f"[red]Could not update configuration:[/] {exc}")
        raise typer.Exit(1) from exc
    console.print(f"[green]Updated[/] {path}")


@config_app.command("validate")
def config_validate(
    offline: bool = typer.Option(False, "--offline", help="Skip network connectivity checks."),
    file_only: bool = typer.Option(
        False, "--file-only", help="Validate values from the config file only."
    ),
) -> None:
    """Validate configuration values and connectivity."""
    try:
        values = read_config_data() if file_only else effective_values(get_settings())
        result = _run(validate_settings(values, check_network=not offline))
    except Exception as exc:
        console.print(f"[red]Invalid configuration:[/] {exc}")
        raise typer.Exit(1) from exc

    table = Table(title=f"Configuration: {result.path}")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Details")
    for check in result.checks:
        if check.ok:
            status = "[green]OK[/]"
        elif check.warning:
            status = "[yellow]WARN[/]"
        else:
            status = "[red]FAIL[/]"
        table.add_row(check.name, status, check.message)
    console.print(table)
    if not result.valid:
        raise typer.Exit(1)


# ------------------------------------------------------------------- catalog
@catalog_app.command("refresh")
def catalog_refresh(
    query: str | None = typer.Option(None, "--query", "-q", help="Search query instead of full library."),
    sort: str = typer.Option("popular", help="popular or newest"),
    include_tags: bool = typer.Option(False, "--include-tags", help="Fetch every model's tags (slow)."),
) -> None:
    """Refresh the cached model catalog."""
    settings = _settings()
    catalog = OllamaCatalog(settings)

    async def run() -> int:
        if query:
            models = await catalog.fetch_models(query=query)
        else:
            models = await catalog.get_models(refresh=True, sort=sort)
        if include_tags:
            for index, model in enumerate(models, 1):
                console.print(f"[{index}/{len(models)}] {model.name}")
                await catalog.get_tags(model.name, refresh=True)
        return len(models)

    count = _run(run())
    console.print(f"[green]Cached {count} models[/]")


@catalog_app.command("list")
def catalog_list(
    text: str | None = typer.Option(None, "--query", "-q"),
    capability: list[str] | None = typer.Option(None, "--capability", "-c"),
    min_size_gb: float | None = typer.Option(None, "--min-size-gb", min=0),
    max_size_gb: float | None = typer.Option(None, "--max-size-gb", min=0),
    days: int | None = typer.Option(None, "--days", min=1, help="Only models updated in the last N days."),
    sort_by: str = typer.Option("name", "--sort", help="name, updated, size or pulls"),
    descending: bool = typer.Option(False, "--desc"),
    limit: int = typer.Option(100, "--limit", min=1),
    include_cloud: bool | None = typer.Option(
        None, "--include-cloud/--no-include-cloud", help="Include cloud-tagged models/tags."
    ),
) -> None:
    """List catalog models with filters."""
    settings = _settings()
    if sort_by not in {"name", "updated", "size", "pulls"}:
        raise typer.BadParameter("sort must be name, updated, size or pulls")
    query = ModelQuery(
        text=text,
        capabilities=capability or [],
        min_size_bytes=int(min_size_gb * 1_000_000_000) if min_size_gb is not None else None,
        max_size_bytes=int(max_size_gb * 1_000_000_000) if max_size_gb is not None else None,
        updated_after=utcnow() - timedelta(days=days) if days else None,
        sort_by=sort_by,
        descending=descending,
        limit=limit,
        include_cloud=settings.include_cloud if include_cloud is None else include_cloud,
    )
    models = _run(MirrorService(settings).catalog_models(query))
    table = Table(title=f"Ollama models ({len(models)})")
    for column in ("Name", "Capabilities", "Parameters", "Size", "Updated", "Pulls"):
        table.add_column(column)
    for model in models:
        size_range = model.size_range_bytes
        if size_range:
            low, high = size_range
            size = f"{low / 1e9:.1f} GB" if low == high else f"{low / 1e9:.1f}-{high / 1e9:.1f} GB"
        else:
            size = "-"
        table.add_row(
            model.name,
            ", ".join(model.capabilities),
            ", ".join(model.parameter_sizes),
            size,
            model.updated_text or "-",
            f"{model.pulls:,}" if model.pulls else "-",
        )
    console.print(table)


# -------------------------------------------------------------------- mirror
@mirror_app.command("pull")
def mirror_pull(
    models: list[str] = typer.Argument(..., help="Model references, e.g. qwen3:4b"),
    force: bool = typer.Option(False, "--force", help="Re-download even if already mirrored."),
) -> None:
    """Download models from the Ollama registry into the mirror."""
    settings = _settings()
    refs = _parse_refs(models, settings)

    async def run() -> list[str]:
        service = MirrorService(settings)
        with _new_progress() as progress:
            result = await service.pull_to_mirror(
                refs, progress=_progress_callback(progress), force=force
            )
        return [item.display_name for item in result]

    result = _run(run())
    console.print(f"[green]Mirrored:[/] {', '.join(result)}")


@mirror_app.command("list")
def mirror_list() -> None:
    """List models in the mirror."""
    settings = _settings()
    models = _run(MirrorService(settings).mirror_models())
    table = Table(title=f"Mirror: {settings.mirror_dir}")
    for column in ("Model", "Size", "Blobs", "Manifest", "Mirrored at"):
        table.add_column(column)
    for model in models:
        table.add_row(
            model.display_name,
            f"{model.size_bytes / 1e9:.2f} GB",
            str(len(model.blobs)),
            model.manifest_digest.removeprefix("sha256:")[:12],
            model.pulled_at.isoformat(timespec="seconds"),
        )
    console.print(table)


@mirror_app.command("import")
def mirror_import(
    models: list[str] = typer.Argument(..., help="Mirrored model references to load into Ollama."),
    force: bool = typer.Option(False, "--force", help="Recreate the model even if installed."),
    from_mirror: Path | None = typer.Option(
        None,
        "--from",
        help="Read directly from another mirror directory instead of the local mirror.",
        exists=True,
        file_okay=False,
        resolve_path=True,
    ),
    targets: list[str] | None = typer.Option(
        None,
        "--target",
        "-t",
        help="Ollama deployment name; repeat for multiple targets (default: default).",
    ),
) -> None:
    """Restore models from a mirror into one or more Ollama daemons (offline)."""
    settings = _settings()
    refs = _parse_refs(models, settings)

    async def run() -> list[OllamaOperationResult]:
        service = MirrorService(settings)
        with _new_progress() as progress:
            return await service.import_to_ollama(
                refs,
                progress=_progress_callback(progress),
                force=force,
                source_mirror=from_mirror,
                targets=targets,
            )

    _print_ollama_results(_run(run()))


@mirror_app.command("backup")
def mirror_backup(
    models: list[str] | None = typer.Argument(
        None, help="Model references to back up (default: the whole mirror)."
    ),
    output: Path | None = typer.Option(
        None, "--output", "-o", help="Archive path (.tar or .tar.gz)."
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing archive."),
    verify: bool = typer.Option(False, "--verify", help="Hash all blobs before writing the archive."),
) -> None:
    """Back up selected models (or the whole mirror) to a portable archive."""
    settings = _settings()
    refs = _parse_refs(models, settings) if models else None
    if output is None:
        output = Path(f"ollama-mirror-backup-{utcnow():%Y%m%d-%H%M%S}.tar")

    async def run() -> Path:
        service = MirrorService(settings)
        with _new_progress() as progress:
            return await service.backup_mirror(
                output, refs, force=force, verify=verify, progress=_progress_callback(progress)
            )

    result = _run(run())
    console.print(f"[green]Backup written:[/] {result}")


@mirror_app.command("restore")
def mirror_restore(
    archive: Path = typer.Argument(
        ..., help="Backup archive created by 'mirror backup'.", exists=True, dir_okay=False
    ),
    models: list[str] | None = typer.Argument(
        None, help="Model references to restore (default: everything in the archive)."
    ),
    force: bool = typer.Option(False, "--force", help="Replace conflicting model tags."),
    into_ollama: bool = typer.Option(
        False,
        "--into-ollama",
        help="After restoring into the mirror, load the models into Ollama.",
    ),
    targets: list[str] | None = typer.Option(
        None,
        "--target",
        "-t",
        help="Ollama deployment name for --into-ollama; repeat for multiple targets.",
    ),
) -> None:
    """Restore models from a backup archive into the local mirror.

    This does not require internet access. Use --into-ollama to also load the
    restored models into one or more running Ollama daemons.
    """
    settings = _settings()
    refs = _parse_refs(models, settings) if models else None

    async def run() -> tuple[list[TransferResult], list[OllamaOperationResult]]:
        service = MirrorService(settings)
        with _new_progress() as progress:
            results = await service.restore_mirror(
                archive, refs, force=force, progress=_progress_callback(progress)
            )
            loaded: list[OllamaOperationResult] = []
            if into_ollama and results:
                load_refs = _parse_refs(
                    [item.reference or item.model for item in results], settings
                )
                loaded = await service.import_to_ollama(
                    load_refs,
                    progress=_progress_callback(progress),
                    force=force,
                    targets=targets,
                )
            return results, loaded

    results, loaded = _run(run())
    for item in results:
        console.print(f"[green]{item.status}:[/] {item.model}")
    _print_ollama_results(loaded)


@mirror_app.command("copy")
def mirror_copy(
    source: Path = typer.Option(
        ...,
        "--from",
        "-f",
        help="Path to another ollama-mirror directory (for example a mounted share).",
        exists=True,
        file_okay=False,
        resolve_path=True,
    ),
    models: list[str] | None = typer.Argument(
        None, help="Model references to copy (default: everything in the source mirror)."
    ),
    force: bool = typer.Option(False, "--force", help="Replace conflicting model tags."),
) -> None:
    """Copy models from another mirror directory into this mirror."""
    settings = _settings()
    refs = _parse_refs(models, settings) if models else None

    async def run() -> list[TransferResult]:
        service = MirrorService(settings)
        with _new_progress() as progress:
            return await service.copy_from_mirror(
                source, refs, force=force, progress=_progress_callback(progress)
            )

    results = _run(run())
    for item in results:
        console.print(f"[green]{item.status}:[/] {item.model}")


@mirror_app.command("verify")
def mirror_verify(
    models: list[str] | None = typer.Argument(None, help="Model references (default: all)."),
    quick: bool = typer.Option(False, "--quick", help="Check sizes only, do not hash blobs."),
) -> None:
    """Verify manifests and blobs in the mirror."""
    settings = _settings()
    refs = _parse_refs(models, settings) if models else None
    results = _run(MirrorService(settings).verify_mirror(refs, full=not quick))
    failed = 0
    for result in results:
        if result.ok:
            console.print(f"[green]OK[/] {result.key}")
        else:
            failed += 1
            console.print(
                f"[red]FAIL[/] {result.key} "
                f"manifest={result.manifest_ok} missing={len(result.missing_blobs)} "
                f"corrupt={len(result.corrupt_blobs)}"
            )
    if failed:
        raise typer.Exit(1)


@mirror_app.command("remove")
def mirror_remove(
    models: list[str] = typer.Argument(..., help="Model references to remove."),
    gc: bool = typer.Option(True, "--gc/--no-gc", help="Remove unreferenced blobs."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation."),
) -> None:
    """Remove models from the mirror."""
    settings = _settings()
    refs = _parse_refs(models, settings)
    if not yes:
        names = ", ".join(ref.display_name for ref in refs)
        if not typer.confirm(f"Remove {names} from the mirror?"):
            raise typer.Exit()
    removed = _run(MirrorService(settings).remove_from_mirror(refs, gc=gc))
    console.print(f"Removed: {', '.join(removed) if removed else 'nothing'}")


# -------------------------------------------------------------------- daemon
@daemon_app.command("targets")
def daemon_targets() -> None:
    """List configured Ollama deployments and their connectivity."""
    settings = _settings()
    statuses = _run(MirrorService(settings).deployment_statuses())
    table = Table(title="Ollama deployments")
    for column in ("Name", "Host", "Available", "Version", "Models", "Error"):
        table.add_column(column)
    for item in statuses:
        table.add_row(
            item.name + (" (default)" if item.is_default else ""),
            item.host,
            "yes" if item.available else "no",
            item.version or "-",
            str(item.model_count) if item.model_count is not None else "-",
            item.error or "-",
        )
    console.print(table)


@daemon_app.command("list")
def daemon_list(
    target: str | None = typer.Option(
        None, "--target", "-t", help="Ollama deployment name (default: default)."
    ),
) -> None:
    """List models installed in one Ollama deployment."""
    settings = _settings()
    service = MirrorService(settings)
    models = _run(service.daemon_models(target=target))
    table = Table(title=f"Ollama daemon: {service.ollama_host_for(target)}")
    for column in ("Model", "Size", "Parameters", "Quantization", "Family", "Modified"):
        table.add_column(column)
    for model in models:
        table.add_row(
            model.name,
            f"{model.size / 1e9:.2f} GB" if model.size else "-",
            model.parameter_size or "-",
            model.quantization or "-",
            model.family or "-",
            model.modified_at.isoformat(timespec="seconds") if model.modified_at else "-",
        )
    console.print(table)


@daemon_app.command("pull")
def daemon_pull(
    models: list[str] = typer.Argument(..., help="Models to pull via the daemon."),
    targets: list[str] | None = typer.Option(
        None,
        "--target",
        "-t",
        help="Ollama deployment name; repeat for multiple targets (default: default).",
    ),
) -> None:
    """Ask selected Ollama daemons to pull models (requires internet)."""
    settings = _settings()

    async def run() -> list[OllamaOperationResult]:
        with _new_progress() as progress:
            return await MirrorService(settings).daemon_pull(
                models, progress=_progress_callback(progress), targets=targets
            )

    _print_ollama_results(_run(run()))


def main() -> None:
    app()