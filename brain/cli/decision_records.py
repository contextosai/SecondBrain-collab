"""Runtime decision-record CLI commands."""

from __future__ import annotations

import json
from typing import Optional

import typer
from rich.json import JSON

from brain.cli._factory import console, get_event_log, get_runtime_decision_store
from brain.decisions import RuntimeDecisionRecord
from brain.decisions.namespace import list_namespaces


def register(decisions_app: typer.Typer) -> None:
    """Register runtime decision-record sub-commands on *decisions_app*."""

    @decisions_app.command("emit")
    def decisions_emit(
        key: str = typer.Option(..., "--key", help="Decision key (e.g. mkt.audience.eligibility)"),
        version: str = typer.Option("1.0.0", "--version", help="Decision version"),
        subject_ids: Optional[str] = typer.Option(
            None, "--subject-ids", help="JSON list of subject IDs"
        ),
        output: Optional[str] = typer.Option(
            None, "--output", help="JSON dict with 'selected' key"
        ),
        confidence: float = typer.Option(1.0, "--confidence", help="Confidence score 0.0–1.0"),
        reason_codes: Optional[str] = typer.Option(
            None, "--reason-codes", help="Comma-separated reason codes"
        ),
        status: str = typer.Option(
            "DECIDED", "--status", help="DECIDED|DEFERRED|REJECTED|ESCALATED"
        ),
        run_id: Optional[str] = typer.Option(None, "--run-id", help="Lineage run ID"),
        intent_ref: Optional[str] = typer.Option(
            None, "--intent-ref", help="Link to goal or intent that triggered this decision"
        ),
        strategy: Optional[str] = typer.Option(
            None, "--strategy", help="Logic path chosen (e.g. direct_answer, synthetic_reasoning)"
        ),
        tags: Optional[str] = typer.Option(
            None, "--tags", help="Comma-separated category labels (e.g. architecture,security)"
        ),
        regret_check: Optional[str] = typer.Option(
            None, "--regret-check", help="Reference to past failures that influenced this decision"
        ),
        vault_mirror: bool = typer.Option(
            False, "--vault-mirror/--no-vault-mirror", help="Also write a markdown mirror to vault"
        ),
    ):
        """Emit a runtime decision record."""
        from brain.config import get_settings

        record = RuntimeDecisionRecord(
            decision_key=key,
            decision_version=version,
            status=status,
            subject_ids=json.loads(subject_ids) if subject_ids else [],
            output=json.loads(output) if output else {},
            confidence=confidence,
            rationale={
                "reason_codes": reason_codes.split(",") if reason_codes else [],
            },
            lineage={"run_id": run_id} if run_id else {},
            intent_ref=intent_ref or "",
            strategy=strategy or "",
            tags=tags.split(",") if tags else [],
            regret_check=regret_check or "",
        )

        store = get_runtime_decision_store()
        vault_path = None
        if vault_mirror:
            vault_path = get_settings().paths.vault
        rid = store.emit(record, event_log=get_event_log(), vault_path=vault_path)
        console.print(f"[green]Emitted:[/green] {rid}")
        if vault_mirror:
            console.print("[dim]Vault mirror written to 03_decisions/[/dim]")

    @decisions_app.command("show")
    def decisions_show(
        record_id: str = typer.Argument(..., help="Record ID to display"),
    ):
        """Show full details of a runtime decision record."""
        store = get_runtime_decision_store()
        rec = store.get(record_id)
        if rec is None:
            console.print(f"[red]Record not found:[/red] {record_id}")
            raise typer.Exit(1)
        console.print(JSON(json.dumps(rec.to_dict(), indent=2)))

    @decisions_app.command("keys")
    def decisions_keys():
        """List all known runtime decision keys."""
        store = get_runtime_decision_store()
        keys = store.list_keys()
        if not keys:
            console.print("[dim]No decision keys recorded yet.[/dim]")
            return
        for k in keys:
            console.print(k)

    @decisions_app.command("stats")
    def decisions_stats(
        decision_key: str = typer.Argument(..., help="Decision key to get stats for"),
    ):
        """Show statistics for a decision key."""
        store = get_runtime_decision_store()
        s = store.stats(decision_key)
        console.print(JSON(json.dumps(s, indent=2)))

    @decisions_app.command("namespaces")
    def decisions_namespaces():
        """Show the canonical decision-key namespace registry."""
        ns = list_namespaces()
        console.print(JSON(json.dumps(ns, indent=2)))
