"""CLI commands for Ollama operability."""

from __future__ import annotations

import json

import typer


def register(app: typer.Typer) -> None:
    @app.command("status")
    def status(
        json_out: bool = typer.Option(False, "--json", help="Output JSON status"),
    ) -> None:
        from brain.integrations.health import ollama_status_snapshot

        payload = ollama_status_snapshot()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        typer.echo(f"host              : {payload['host']}")
        typer.echo(f"chat_model        : {payload['chat_model']}")
        typer.echo(f"embedding_backend : {payload['active_embedding_backend']}")
        typer.echo(f"embedding_model   : {payload['embedding_model']}")
        typer.echo(f"reachable         : {'yes' if payload['health_reachable'] else 'no'}")
        typer.echo(f"message           : {payload['message']}")

        if not payload["health_reachable"]:
            raise typer.Exit(1)
