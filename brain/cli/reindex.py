"""Reindex commands for full rebuilds and integrity repair."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.table import Table

from brain.cli._factory import console, get_event_log, get_file_hash_store, get_vector_store
from brain.config import get_settings
from brain.ingest import IngestOptions, IngestService, ReindexIntegrityService
from brain.interactive_prompt import prompt_confirm


def register(parent_app: typer.Typer) -> None:
    app = typer.Typer(
        help="Rebuild, verify, and repair vector/hash index integrity.",
        invoke_without_command=True,
    )
    parent_app.add_typer(app, name="reindex")

    @app.callback()
    def reindex_callback(
        ctx: typer.Context,
        path: Optional[Path] = typer.Option(
            None, "--path", "-p", help="Path to re-ingest (defaults to vault)"
        ),
        include: Optional[str] = typer.Option(
            None, "--include", "-i", help="Comma-separated glob filters (e.g. 'docs/**,*.md')"
        ),
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
    ) -> None:
        """Clear all embeddings and file hashes, then re-ingest from scratch."""
        if ctx.invoked_subcommand is not None:
            return
        _run_full_reindex(path=path, include=include, yes=yes)

    @app.command("verify")
    def verify(
        path: Optional[Path] = typer.Option(
            None, "--path", "-p", help="Path to verify (defaults to vault)"
        ),
        include: Optional[str] = typer.Option(
            None, "--include", "-i", help="Comma-separated glob filters"
        ),
        as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
    ) -> None:
        """Verify drift between tracked files and vector/hash state."""
        _, _, _, integrity, target_path, ingest_options = _build_reindex_services(path, include)
        report = integrity.verify(target_path, ingest_options)
        if as_json:
            typer.echo(
                json.dumps(
                    {
                        "ok": report.ok,
                        "target_path": report.target_path,
                        "checked_paths": report.checked_paths,
                        "drifted": [
                            {
                                "path": item.path,
                                "status": item.status,
                                "reasons": item.reasons,
                                "tracked_chunk_count": item.tracked_chunk_count,
                                "vector_chunk_count": item.vector_chunk_count,
                            }
                            for item in report.drifted
                        ],
                    },
                    ensure_ascii=True,
                    sort_keys=True,
                )
            )
            if not report.ok:
                raise typer.Exit(1)
            return

        if report.ok:
            console.print(f"[green]OK[/green] Reindex integrity clean for {report.target_path}")
            return

        table = Table(title="Reindex Drift")
        table.add_column("Path", style="cyan")
        table.add_column("Status", style="yellow")
        table.add_column("Reasons", style="magenta")
        table.add_column("Tracked", justify="right")
        table.add_column("Vector", justify="right")
        for item in report.drifted:
            table.add_row(
                item.path,
                item.status,
                ", ".join(item.reasons),
                str(item.tracked_chunk_count),
                str(item.vector_chunk_count),
            )
        console.print(table)
        raise typer.Exit(1)

    @app.command("repair")
    def repair(
        path: Optional[Path] = typer.Option(
            None, "--path", "-p", help="Repair this path (defaults to vault)"
        ),
        include: Optional[str] = typer.Option(
            None, "--include", "-i", help="Comma-separated glob filters"
        ),
        all_paths: bool = typer.Option(
            False,
            "--all",
            help="Repair every drifted path under the target path.",
        ),
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
    ) -> None:
        """Repair only paths that have vector/hash drift."""
        (
            _event_log,
            _vector_store,
            _file_hash_store,
            integrity,
            target_path,
            ingest_options,
        ) = _build_reindex_services(path, include)
        report = integrity.verify(target_path, ingest_options)
        if report.ok:
            console.print(f"[green]OK[/green] No reindex drift found for {report.target_path}")
            return
        if not all_paths and path is None:
            console.print(
                "[red]Error:[/red] Use `sb reindex repair --all` to repair all drifted paths "
                "or `--path <file>` to repair one target."
            )
            raise typer.Exit(1)
        if not yes:
            if not prompt_confirm(
                console=console,
                prompt=f"Repair {len(report.drifted)} drifted path(s) under {report.target_path}?",
                default=False,
                history_name="reindex_repair_confirm",
            ):
                console.print("[dim]Repair cancelled.[/dim]")
                raise typer.Exit(0)
        result = integrity.repair(report.drifted, ingest_options)
        table = Table(title="Reindex Repair")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", justify="right", style="green")
        table.add_row("Drifted paths", str(len(report.drifted)))
        table.add_row("Repaired", str(result.repaired))
        table.add_row("Removed stale entries", str(result.removed))
        table.add_row("Failed", str(result.failed))
        console.print(table)
        if result.failed:
            raise typer.Exit(1)


def _build_reindex_services(path: Optional[Path], include: Optional[str]):
    settings = get_settings()
    target_path = Path(path).resolve() if path else settings.paths.vault
    if not target_path.exists():
        console.print(f"[red]Error:[/red] Path does not exist: {target_path}")
        raise typer.Exit(1)

    event_log = get_event_log()
    vector_store = get_vector_store()
    file_hash_store = get_file_hash_store()
    ingest_service = IngestService(vector_store, file_hash_store, event_log)
    include_globs = tuple(g.strip() for g in include.split(",") if g.strip()) if include else ()
    ingest_options = IngestOptions(
        supported_extensions=tuple(settings.ingest.supported_extensions),
        recursive=True,
        skip_hidden=settings.ingest.skip_hidden,
        trusted_root=target_path if target_path.is_dir() else target_path.parent,
        incremental=False,
        force=True,
        max_chunk_size=settings.chunking.max_chunk_size,
        overlap=settings.chunking.overlap,
        continue_on_error=True,
        include_globs=include_globs,
    )
    return (
        event_log,
        vector_store,
        file_hash_store,
        ReindexIntegrityService(ingest_service),
        target_path,
        ingest_options,
    )


def _run_full_reindex(path: Optional[Path], include: Optional[str], yes: bool) -> None:
    event_log, vector_store, file_hash_store, _integrity, target_path, ingest_options = (
        _build_reindex_services(path, include)
    )
    if not yes:
        if not prompt_confirm(
            console=console,
            prompt=(
                "This will clear all embeddings and file hashes, then re-ingest "
                f"{target_path}. Continue?"
            ),
            default=False,
            history_name="reindex_confirm",
        ):
            console.print("[dim]Reindex cancelled.[/dim]")
            raise typer.Exit(0)

    with console.status("[bold yellow]Clearing vector store..."):
        vectors_cleared = vector_store.clear_all()
    console.print(f"  Cleared {vectors_cleared} embeddings from vector store.")

    with console.status("[bold yellow]Clearing file hash store..."):
        hashes_cleared = file_hash_store.clear_all()
    console.print(f"  Cleared {hashes_cleared} file hash records.")

    ingest_service = IngestService(vector_store, file_hash_store, event_log)
    with console.status("[bold green]Re-ingesting files..."):
        summary = ingest_service.ingest_path(target_path, ingest_options)

    event_log.log_event(
        event_type="reindex",
        actor="cli",
        inputs={"path": str(target_path)},
        outputs={
            "vectors_cleared": vectors_cleared,
            "hashes_cleared": hashes_cleared,
            "files_indexed": summary.indexed_count,
            "total_chunks": summary.total_chunks,
        },
    )

    table = Table(title="Reindex Summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right", style="green")
    table.add_row("Embeddings cleared", str(vectors_cleared))
    table.add_row("Hash records cleared", str(hashes_cleared))
    table.add_row("Files re-indexed", str(summary.indexed_count))
    table.add_row("Total chunks", str(summary.total_chunks))
    if summary.error_count > 0:
        table.add_row("Errors", str(summary.error_count))
    console.print(table)
