"""CLI for the low-level SQL runner.

Exposes ``sb sql run "<SELECT …>"`` — a thin user-facing surface over
:class:`brain.agent.execution_guard.ExecutionGuard`. Every query still goes
through the guard's read-only AST check, the SQLite ``query_only`` PRAGMA,
the wall-clock deadline, and the anomaly-recovery loop, so this command
inherits the safety contract rather than reinventing it.

Use it when you want to inspect a SQLite domain DB (``runtime_db``,
``memory_db``, …) by hand, sanity-check a query the data agent generated,
or eyeball the per-clause SQL shape extracted from a statement. For
natural-language questions, prefer ``sb data-agent ask``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()
err_console = Console(stderr=True)

# Map ExecutionGuard error codes to the process exit code the CLI surfaces.
# 0 = success, 2 = caller error (bad SQL / safety reject), 3 = engine error
# (timeout, runtime failure). Aligns with how `sb agent eval` uses 2 for
# "test rejected" and lets shell scripts branch on `$?` without parsing
# JSON.
_EXIT_BY_ERROR_CODE: dict[str, int] = {
    "invalid_sql": 2,
    "unsafe_sql": 2,
    "unverifiable_sql": 2,
    "budget_exceeded": 3,
    "query_timeout": 3,
    "sqlite_operational_error": 3,
    "recovery_exhausted": 3,
}


def register(app: typer.Typer) -> None:
    """Register the ``sb sql`` subcommands on a Typer app."""

    @app.command("run")
    def run(
        query: str = typer.Argument(
            ..., help='Read-only SQL, e.g. "SELECT * FROM events LIMIT 5".'
        ),
        db: Optional[Path] = typer.Option(
            None,
            "--db",
            help="SQLite file. Defaults to Settings.paths.db_path (multi-domain attach mode).",
        ),
        timeout: float = typer.Option(
            30.0,
            "--timeout",
            help="Wall-clock deadline in seconds; the query is aborted past this.",
            min=0.05,
        ),
        no_recover: bool = typer.Option(
            False,
            "--no-recover",
            help="Disable the 3-attempt anomaly-recovery loop; return the first error verbatim.",
        ),
        limit_rows: int = typer.Option(
            50,
            "--limit-rows",
            help="Maximum rows to render in table mode; ignored when --json is set.",
            min=1,
        ),
        json_out: bool = typer.Option(
            False, "--json", help="Emit the full ExecutionGuard result as JSON to stdout."
        ),
    ) -> None:
        """Run a read-only SQL query through the safety-guarded executor."""
        from brain.agent.execution_guard import ExecutionGuard
        from brain.config import get_settings

        settings = get_settings()
        db_path = Path(db) if db is not None else Path(settings.paths.db_path)

        guard = ExecutionGuard(db_path=db_path, settings=settings)
        result = guard.execute_query(
            sql=query,
            db_path=db_path,
            detect_and_recover=not no_recover,
            timeout_s=timeout,
        )

        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            raise typer.Exit(code=_exit_code(result))

        _render_human(result, limit_rows=limit_rows)
        raise typer.Exit(code=_exit_code(result))


def _exit_code(result: dict) -> int:
    if result.get("status") == "ok":
        return 0
    return _EXIT_BY_ERROR_CODE.get(str(result.get("error_code") or ""), 1)


def _render_human(result: dict, *, limit_rows: int) -> None:
    status = result.get("status")
    if status != "ok":
        code = result.get("error_code") or "unknown"
        err_console.print(
            Panel.fit(
                f"[bold red]{code}[/bold red]\n{result.get('error', '')}",
                title="SQL error",
                border_style="red",
            )
        )
        if code == "query_timeout":
            err_console.print(
                f"  elapsed={result.get('elapsed_s')}s  limit={result.get('limit_s')}s"
            )
        sql = result.get("sql")
        if sql:
            err_console.print(f"  sql: {sql}")
        return

    columns = result.get("columns") or []
    rows = result.get("rows") or []
    table = Table(show_header=True, header_style="bold cyan")
    for col in columns:
        table.add_column(str(col))
    rendered = rows[:limit_rows]
    for row in rendered:
        if isinstance(row, dict):
            table.add_row(*[_fmt_cell(row.get(col)) for col in columns])
        else:
            table.add_row(*[_fmt_cell(v) for v in row])
    console.print(table)

    truncated = len(rows) - len(rendered)
    if truncated > 0:
        console.print(f"  (+{truncated} more rows; pass --limit-rows to widen)")
    console.print(f"  [dim]{len(rows)} row(s){_assumption_tag(result)}[/dim]")

    shape = result.get("sql_shape") or {}
    if shape:
        bits = ", ".join(f"{k}={'|'.join(v)}" for k, v in shape.items())
        console.print(f"  [dim]shape: {bits}[/dim]")


def _fmt_cell(value: object) -> str:
    if value is None:
        return "[dim]NULL[/dim]"
    text = str(value)
    return text if len(text) <= 80 else text[:77] + "…"


def _assumption_tag(result: dict) -> str:
    parts = []
    corrections = result.get("corrections") or []
    if corrections:
        parts.append(f"{len(corrections)} auto-correction(s)")
    anomalies = result.get("anomalies") or []
    if anomalies:
        parts.append(f"{len(anomalies)} anomaly(ies)")
    return f"  [{', '.join(parts)}]" if parts else ""


__all__ = ["register"]


# Allow ``python -m brain.cli.sql_cmd "SELECT 1"`` for quick smoke tests
# without bringing up the whole `sb` CLI.
if __name__ == "__main__":  # pragma: no cover
    sub_app = typer.Typer(no_args_is_help=True)
    register(sub_app)
    sub_app(sys.argv[1:])
