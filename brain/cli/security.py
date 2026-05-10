"""Security and consent commands."""

import json

import typer
from rich.json import JSON

from brain.cli._factory import console, get_consent_store


def register(security_app: typer.Typer) -> None:
    @security_app.command("consent-set")
    def consent_set(
        subject_id: str = typer.Argument(...),
        scope: str = typer.Argument(...),
        granted: bool = typer.Option(True, "--granted/--denied"),
    ):
        consent_id = get_consent_store().set_consent(
            subject_id=subject_id, scope=scope, granted=granted
        )
        console.print(f"[green]Consent recorded:[/green] {consent_id}")

    @security_app.command("consent-list")
    def consent_list(subject_id: str = typer.Argument(...)):
        rows = get_consent_store().list_subject(subject_id)
        console.print(JSON(json.dumps(rows, indent=2)))
