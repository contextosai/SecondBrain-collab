"""Memory benchmark dataset download CLI commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.table import Table

from brain.cli._factory import console
from brain.evals.memory import (
    download_memory_benchmark_datasets,
    list_memory_benchmark_datasets,
)


benchmark_datasets_app = typer.Typer(help="Download public memory benchmark datasets.")


@benchmark_datasets_app.command("list")
def memory_benchmark_datasets_list(
    include_large: bool = typer.Option(False, "--include-large"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """List known public memory benchmark dataset download targets."""
    payload = {
        "datasets": list_memory_benchmark_datasets(include_large=include_large),
        "default_out": "data/memory-benchmarks",
    }
    if json_out:
        typer.echo(json.dumps(payload, indent=2))
        return
    table = Table(title="Memory Benchmark Datasets")
    table.add_column("Key", style="cyan")
    table.add_column("Suite", style="green")
    table.add_column("Variant", style="magenta")
    table.add_column("Size", style="yellow")
    table.add_column("Large", style="red")
    for row in payload["datasets"]:
        table.add_row(
            str(row["key"]),
            str(row["suite"]),
            str(row["variant"]),
            str(row["size_hint"]),
            "yes" if row["large"] else "no",
        )
    console.print(table)


@benchmark_datasets_app.command("download")
def memory_benchmark_datasets_download(
    suite: str = typer.Option("locomo", "--suite"),
    variant: Optional[str] = typer.Option(None, "--variant"),
    out: Path = typer.Option(Path("data/memory-benchmarks"), "--out"),
    include_large: bool = typer.Option(False, "--include-large"),
    force: bool = typer.Option(False, "--force"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """Download public memory benchmark datasets into a local directory."""
    try:
        results = download_memory_benchmark_datasets(
            suite=suite,
            variant=variant,
            out_dir=out,
            include_large=include_large,
            force=force,
        )
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    payload = {"downloads": [result.as_dict() for result in results]}
    if json_out:
        typer.echo(json.dumps(payload, indent=2))
        return
    table = Table(title="Downloaded Memory Benchmark Datasets")
    table.add_column("Key", style="cyan")
    table.add_column("Path", style="green")
    table.add_column("Files", style="yellow")
    table.add_column("Status", style="magenta")
    for result in results:
        table.add_row(
            result.key,
            str(result.path),
            str(len(result.files)),
            "skipped" if result.skipped else "downloaded",
        )
    console.print(table)
