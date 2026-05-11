"""CLI for the operational Indriya source runtime."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer
from rich.table import Table

from brain.cli._factory import console, get_indriya_service
from brain.config import get_settings
from brain.time_policy import format_human_datetime


def register(indriya_app: typer.Typer) -> None:
    @indriya_app.command("sources")
    def list_sources(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List built-in Indriya sources and their current state."""
        service = get_indriya_service()
        rows = [item.model_dump(mode="json") for item in service.list_sources()]
        if json_out:
            typer.echo(json.dumps({"sources": rows}, indent=2))
            return

        table = Table(title=f"Indriya Sources ({len(rows)})")
        table.add_column("Source", style="cyan")
        table.add_column("Enabled", style="white")
        table.add_column("Kind", style="white")
        table.add_column("Status", style="white")
        table.add_column("Last Error", style="red", max_width=48)
        for row in rows:
            table.add_row(
                str(row["profile_id"]),
                "yes" if row["enabled"] else "no",
                str(row["source_kind"]),
                str(row["status"]),
                str(row.get("last_error") or ""),
            )
        console.print(table)

    @indriya_app.command("enable")
    def enable_source(
        source: str = typer.Argument(..., help="Source profile id"),
        path: Optional[list[Path]] = typer.Option(None, "--path", help="Override source path(s)"),
        host: Optional[str] = typer.Option(None, "--host", help="Browser clip host override"),
        port: Optional[int] = typer.Option(None, "--port", help="Browser clip port override"),
        endpoint: Optional[str] = typer.Option(
            None, "--endpoint", help="Browser clip localhost endpoint override"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Enable one Indriya source."""
        service = get_indriya_service()
        overrides: dict[str, object] = {}
        if path:
            if source == "files":
                overrides["paths"] = [str(item.resolve()) for item in path]
            else:
                overrides["path"] = str(path[0].resolve())
        if host:
            overrides["host"] = host
        if port:
            overrides["port"] = port
        if endpoint:
            overrides["endpoint"] = endpoint
        state = service.enable_source(source, config_overrides=overrides or None)
        payload = state.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Enabled[/green] {payload['profile_id']}")

    @indriya_app.command("disable")
    def disable_source(
        source: str = typer.Argument(..., help="Source profile id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Disable one Indriya source."""
        service = get_indriya_service()
        state = service.disable_source(source)
        payload = state.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[yellow]Disabled[/yellow] {payload['profile_id']}")

    @indriya_app.command("run")
    def run_sources(
        source: Optional[list[str]] = typer.Option(
            None, "--source", help="Only run selected source ids"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run enabled Indriya sources once."""
        service = get_indriya_service()
        results = [item.model_dump(mode="json") for item in service.run_once(source_ids=source)]
        if json_out:
            typer.echo(json.dumps({"results": results}, indent=2))
            return
        for item in results:
            console.print(
                f"{item['source_id']}: status={item['status']} seen={item['items_seen']} ingested={item['items_ingested']}"  # noqa: E501
            )

    @indriya_app.command("watch")
    def watch_sources(
        source: Optional[list[str]] = typer.Option(
            None, "--source", help="Only watch selected source ids"
        ),
        interval_seconds: Optional[int] = typer.Option(
            None, "--interval-seconds", help="Polling interval override"
        ),
    ) -> None:
        """Watch enabled Indriya sources continuously."""
        service = get_indriya_service()
        console.print("[bold green]Indriya watching[/bold green]")
        service.watch(interval_seconds=interval_seconds, source_ids=source)

    @indriya_app.command("health")
    def health(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show Indriya runtime health and source state."""
        service = get_indriya_service()
        payload = service.health()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]Indriya:[/bold] enabled={payload['enabled']} sources={payload['source_count']} enabled_sources={payload['enabled_count']}"  # noqa: E501
        )

    @indriya_app.command("doctor")
    def doctor(
        stale_after_hours: int = typer.Option(24, "--stale-after-hours"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Diagnose stale or failing Indriya sources."""
        service = get_indriya_service()
        payload = service.doctor(stale_after_hours=stale_after_hours)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if payload["ok"] and not payload["issues"]:
            console.print("[green]No Indriya issues detected.[/green]")
            return
        for issue in payload["issues"]:
            console.print(f"- [{issue['severity']}] {issue['source_id']}: {issue['message']}")

    @indriya_app.command("recent")
    def recent(
        hours: int = typer.Option(24, "--hours", min=1, help="Recent context window"),
        limit: int = typer.Option(20, "--limit", min=1, max=100, help="Max captures to show"),
        source: Optional[list[str]] = typer.Option(
            None, "--source", help="Only include selected source ids"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show recent Indriya-backed captures and source aggregates."""
        service = get_indriya_service()
        payload = service.recent_context(hours=hours, limit=limit, source_ids=source)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]Recent:[/bold] captures={payload['capture_count']} window={payload['window_hours']}h"  # noqa: E501
        )
        for item in payload["items"]:
            captured_at = datetime.fromisoformat(str(item["captured_at"]).replace("Z", "+00:00"))
            console.print(
                f"- {format_human_datetime(captured_at, get_settings())} | "
                f"{item['source_type']} | "
                f"{item.get('title_hint') or item.get('source_ref') or item['capture_id']}"
            )

    @indriya_app.command("insights")
    def insights(
        hours: int = typer.Option(24, "--hours", min=1, help="Insight window"),
        limit: int = typer.Option(30, "--limit", min=1, max=150, help="Max captures to analyze"),
        source: Optional[list[str]] = typer.Option(
            None, "--source", help="Only include selected source ids"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Summarize recent Indriya context into a compact personal snapshot."""
        service = get_indriya_service()
        payload = service.insights(hours=hours, limit=limit, source_ids=source)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(payload["summary"])
        for line in payload["highlights"]:
            console.print(f"- {line}")
