"""CLI commands for optional integration stack health."""

from __future__ import annotations

import json

import typer


def register(app: typer.Typer) -> None:
    @app.command("check")
    def check(
        json_out: bool = typer.Option(False, "--json", help="Output JSON status"),
    ) -> None:
        from brain.integrations.health import stack_status_snapshot

        payload = stack_status_snapshot()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            raise typer.Exit(0 if payload["ok"] else 1)

        typer.echo("SecondBrain Stack Health")
        typer.echo("========================")
        for name, status in payload["services"].items():
            enabled = status.get("enabled", True)
            state = "DISABLED" if not enabled else ("OK" if status["health_reachable"] else "FAIL")
            typer.echo(f"{name:<8} {state:<8} mode={status.get('mode', 'n/a')} {status['message']}")

        raise typer.Exit(0 if payload["ok"] else 1)
