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
from .config import Settings, get_settings
from .models import ModelQuery, ProgressEvent, TransferResult, utcnow
from .service import MirrorService, parse_refs

app = typer.Typer(
    name="ollama-mirror",
    help="Mirror the Ollama open model library and restore models while offline.",
    no_args_is_help=True,
)
catalog_app = typer.Typer(help="Browse and cache the Ollama model catalog.", no_args_is_help=True)
mirror_app = typer.Typer(help="Manage the local mirror.", no_args_is_help=True)
daemon_app = typer.Typer(help="Interact with the Ollama daemon.", no_args_is_help=True)
app.add_typer(catalog_app, name="catalog")
app.add_typer(mirror_app, name="mirror")
app.add_typer(daemon_app, name="daemon")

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
    settings = get_settings()
    settings.ensure_directories()
    return settings


def _progress_callback(progress: Progress) -> Any:
    tasks: dict[str, TaskID] = {}

    def callback(event: ProgressEvent) -> None:
        if event.kind == "status":
            if event.message:
                progress.console.print(event.message)
            return
        key = event.digest or event.model or event.kind
        if key not in tasks:
            description = f"{event.kind} {event.model or ''} {event.digest[:12] if event.digest else ''}".strip()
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
    from .tui.app import run_tui

    run_tui(_settings())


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
    min_size_gb: float | None = typer.Option(None, "--min-size-gb"),
    max_size_gb: float | None = typer.Option(None, "--max-size-gb"),
    days: int | None = typer.Option(None, "--days", help="Only models updated in the last N days."),
    sort_by: str = typer.Option("name", "--sort", help="name, updated, size or pulls"),
    descending: bool = typer.Option(False, "--desc"),
    limit: int = typer.Option(100, "--limit"),
) -> None:
    """List catalog models with filters."""
    settings = _settings()
    query = ModelQuery(
        text=text,
        capabilities=capability or [],
        min_size_bytes=int(min_size_gb * 1_000_000_000) if min_size_gb is not None else None,
        max_size_bytes=int(max_size_gb * 1_000_000_000) if max_size_gb is not None else None,
        updated_after=utcnow() - timedelta(days=days) if days else None,
        sort_by=sort_by,
        descending=descending,
        limit=limit,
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
    refs = parse_refs(models, settings)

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
) -> None:
    """Restore models from a mirror into the running Ollama daemon (offline)."""
    settings = _settings()
    refs = parse_refs(models, settings)

    async def run() -> list[dict[str, Any]]:
        service = MirrorService(settings)
        with _new_progress() as progress:
            return await service.import_to_ollama(
                refs,
                progress=_progress_callback(progress),
                force=force,
                source_mirror=from_mirror,
            )

    result = _run(run())
    for item in result:
        console.print(f"[green]{item['status']}:[/] {item['model']}")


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
    refs = parse_refs(models, settings) if models else None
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
        help="After restoring into the mirror, load the models into the Ollama daemon.",
    ),
) -> None:
    """Restore models from a backup archive into the local mirror.

    This does not require internet access. Use --into-ollama to also load the
    restored models into a running Ollama daemon.
    """
    settings = _settings()
    refs = parse_refs(models, settings) if models else None

    async def run() -> tuple[list[TransferResult], list[dict[str, Any]]]:
        service = MirrorService(settings)
        with _new_progress() as progress:
            results = await service.restore_mirror(
                archive, refs, force=force, progress=_progress_callback(progress)
            )
            loaded: list[dict[str, Any]] = []
            if into_ollama and results:
                load_refs = parse_refs(
                    [item.reference or item.model for item in results], settings
                )
                loaded = await service.import_to_ollama(
                    load_refs, progress=_progress_callback(progress), force=force
                )
            return results, loaded

    results, loaded = _run(run())
    for item in results:
        console.print(f"[green]{item.status}:[/] {item.model}")
    for loaded_item in loaded:
        console.print(f"[green]ollama {loaded_item['status']}:[/] {loaded_item['model']}")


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
    refs = parse_refs(models, settings) if models else None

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
    refs = parse_refs(models, settings) if models else None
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
    refs = parse_refs(models, settings)
    if not yes:
        names = ", ".join(ref.display_name for ref in refs)
        if not typer.confirm(f"Remove {names} from the mirror?"):
            raise typer.Exit()
    removed = _run(MirrorService(settings).remove_from_mirror(refs, gc=gc))
    console.print(f"Removed: {', '.join(removed) if removed else 'nothing'}")


# -------------------------------------------------------------------- daemon
@daemon_app.command("list")
def daemon_list() -> None:
    """List models installed in the Ollama daemon."""
    settings = _settings()
    models = _run(MirrorService(settings).daemon_models())
    table = Table(title=f"Ollama daemon: {settings.ollama_host}")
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
def daemon_pull(models: list[str] = typer.Argument(..., help="Models to pull via the daemon.")) -> None:
    """Ask the Ollama daemon to pull models (requires internet)."""
    settings = _settings()

    async def run() -> None:
        with _new_progress() as progress:
            await MirrorService(settings).daemon_pull(models, progress=_progress_callback(progress))

    _run(run())
    console.print("[green]Done[/]")


def main() -> None:
    app()