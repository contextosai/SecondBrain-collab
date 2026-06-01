"""`sb compress` — content-aware, reversible compression of large payloads.

Shrinks a tool output, log dump, search result, or JSON array to a high-signal
digest while keeping the reduction reversible: every dropped span is recoverable
through the embedded ``<<restore:HASH>>`` marker.

    sb compress run results.json            # compress a file, print the digest
    cat build.log | sb compress run -       # read from stdin
    sb compress run big.json --stats        # show savings only, not the digest

See :mod:`brain.kernel.compression` for the underlying engine.
"""

from __future__ import annotations

import sys
from pathlib import Path

import typer
from rich.table import Table

from brain.cli._factory import console

compress_app = typer.Typer(help="Content-aware, reversible compression of large payloads.")


def _read_input(source: str) -> str:
    if source == "-":
        return sys.stdin.read()
    path = Path(source)
    if not path.exists():
        console.print(f"[red]No such file:[/] {source}")
        raise typer.Exit(code=1)
    return path.read_text(encoding="utf-8", errors="replace")


@compress_app.command("run")
def run(
    source: str = typer.Argument(..., help="File to compress, or '-' for stdin."),
    query: str = typer.Option(
        "", "--query", "-q", help="Active intent — biases toward relevant rows."
    ),
    stats: bool = typer.Option(False, "--stats", help="Print savings only, not the digest."),
    json_out: bool = typer.Option(False, "--json", help="Emit a machine-readable JSON report."),
) -> None:
    """Compress SOURCE and print the digest plus token savings."""
    from brain.kernel.compression import compress_content

    content = _read_input(source)
    result = compress_content(content, query=query)

    if json_out:
        import json as _json

        console.print_json(
            _json.dumps(
                {
                    "content_type": result.content_type.value,
                    "strategy": result.strategy,
                    "tokens_before": result.tokens_before,
                    "tokens_after": result.tokens_after,
                    "tokens_saved": result.tokens_saved,
                    "ratio": round(result.ratio, 4),
                    "restore_hash": result.restore_hash,
                    "compressed": result.compressed,
                    "metadata": result.metadata,
                }
            )
        )
        return

    table = Table(show_header=False, box=None)
    table.add_row("content type", result.content_type.value)
    table.add_row("strategy", result.strategy)
    table.add_row("tokens", f"{result.tokens_before:,} → {result.tokens_after:,}")
    table.add_row("saved", f"{result.tokens_saved:,} ({result.ratio:.0%})")
    if result.restore_hash:
        table.add_row("restore", result.restore_hash)
    console.print(table)

    if stats:
        return
    if not result.changed:
        console.print("[yellow]No worthwhile compression — payload passed through unchanged.[/]")
        return
    console.print("\n[bold]Digest:[/]")
    console.print(result.compressed)


@compress_app.command("restore")
def restore(
    marker_or_hash: str = typer.Argument(..., help="A restore hash or '<<restore:HASH>>' marker."),
) -> None:
    """Resolve a restore marker/hash to its original payload (same process only).

    The reversible store is in-process and TTL-bounded — restore works within a
    running ``sb serve`` / chat session, not across separate CLI invocations.
    """
    from brain.kernel.compression import retrieve_original

    original = retrieve_original(marker_or_hash)
    if original is None:
        console.print(
            "[yellow]No original found for that marker (unknown, expired, or different process).[/]"
        )
        raise typer.Exit(code=1)
    console.print(original)


@compress_app.command("stats")
def stats(
    json_out: bool = typer.Option(False, "--json", help="Emit a machine-readable JSON report."),
) -> None:
    """Show process-wide compression savings per strategy.

    Tallies fresh compression attempts since process start (cache hits and
    below-threshold skips are not counted). In a one-shot CLI run this reflects
    only this invocation; inside a running ``sb serve`` / chat session it
    accumulates across the session.
    """
    from brain.kernel.compression import get_compression_metrics, get_reversible_store

    metrics = get_compression_metrics()
    snapshot = metrics.snapshot()
    totals = metrics.totals
    store_stats = get_reversible_store().stats

    if json_out:
        import json as _json

        console.print_json(
            _json.dumps(
                {
                    "strategies": {
                        name: {
                            "count": s.count,
                            "tokens_before": s.tokens_before,
                            "tokens_after": s.tokens_after,
                            "tokens_saved": s.tokens_saved,
                            "avg_ratio": round(s.avg_ratio, 4),
                        }
                        for name, s in snapshot.items()
                    },
                    "totals": {
                        "count": totals.count,
                        "tokens_saved": totals.tokens_saved,
                        "avg_ratio": round(totals.avg_ratio, 4),
                    },
                    "reversible_store": store_stats,
                }
            )
        )
        return

    if not snapshot:
        console.print("[yellow]No compression activity recorded in this process.[/]")
        return

    table = Table(title="Compression savings by strategy")
    table.add_column("strategy")
    table.add_column("count", justify="right")
    table.add_column("tokens saved", justify="right")
    table.add_column("avg ratio", justify="right")
    for name, s in snapshot.items():
        table.add_row(name, str(s.count), f"{s.tokens_saved:,}", f"{s.avg_ratio:.0%}")
    table.add_section()
    table.add_row(
        "[bold]TOTAL[/]",
        str(totals.count),
        f"[bold]{totals.tokens_saved:,}[/]",
        f"{totals.avg_ratio:.0%}",
    )
    console.print(table)
    console.print(
        f"\nReversible store: {store_stats['entries']} live entries, "
        f"{store_stats['hit_count']} hits / {store_stats['miss_count']} misses."
    )


def register(app: typer.Typer) -> None:
    app.add_typer(compress_app, name="compress")
