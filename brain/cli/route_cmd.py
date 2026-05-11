"""sb route — score a query against the command registry."""

from __future__ import annotations

import typer
from rich.table import Table

from brain.cli._factory import console


def register(app: typer.Typer) -> None:
    @app.command("route")
    def route_query(
        query_tokens: list[str] = typer.Argument(
            ...,
            metavar="QUERY",
            help="Natural-language query to route. Prefix with 'query' for compatibility if desired.",  # noqa: E501
        ),
        limit: int = typer.Option(5, "--limit", "-n"),
        json_out: bool = typer.Option(False, "--json"),
        threshold: float = typer.Option(0.0, "--threshold", help="Min score to show"),
    ) -> None:
        """Route a natural-language query to matching sb commands.

        Examples::

            sb route "what should I do next today"
            sb route "prepare me for my next meeting"
            sb route query "show me commands for project continuity"
        """
        query_parts = list(query_tokens)
        if query_parts and query_parts[0] == "query":
            query_parts = query_parts[1:]
        query = " ".join(query_parts).strip()
        if not query:
            raise typer.BadParameter("Provide a query to route.")
        _run_route(query, limit=limit, json_out=json_out, threshold=threshold)


def _run_route(
    query: str,
    *,
    limit: int,
    json_out: bool,
    threshold: float,
) -> None:
    import json as _json

    from brain.routing.dispatcher import dispatch_query

    result = dispatch_query(query, limit=limit)

    if json_out:
        typer.echo(_json.dumps(result.to_dict(), indent=2))
        return

    if not result.matches:
        console.print("[yellow]No matches found.[/yellow]")
        raise typer.Exit(1)

    table = Table("Rank", "Command", "Score", "Matched Tokens")
    shown = 0
    for i, m in enumerate(result.matches, 1):
        if m.score < threshold:
            continue
        table.add_row(
            str(i),
            m.entry.name,
            f"{m.score:.3f}",
            ", ".join(m.matched_tokens),
        )
        shown += 1

    if shown == 0:
        console.print(f"[yellow]No matches above threshold {threshold}.[/yellow]")
        raise typer.Exit(1)

    console.print(table)
