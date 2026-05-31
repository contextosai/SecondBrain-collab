"""`sb governance` — inspect and operate the live-path governance gate.

Surfaces the charter, release tuple, and kill switch that the chat agent enforces
at runtime (see :mod:`brain.agent.governance`). The kill switch is durable (a small
JSON file under the state dir), so engaging it here is honoured by a running
``sb serve`` process — the break-glass stop for harness-audit control #38.
"""

from __future__ import annotations

import json

import typer
from rich.table import Table

from brain.cli._factory import console

governance_app = typer.Typer(help="Inspect and operate the live agent governance gate.")


def _gate():
    from brain.agent.governance import build_governance_gate
    from brain.config import get_settings

    settings = get_settings()
    gate = build_governance_gate(
        settings,
        agent_name="chat_agent",
        provider="",
        model="",
        db_path=settings.paths.state_dir,
    )
    if gate is None:
        console.print("[yellow]Governance is disabled[/] (policies.governance_enabled = false).")
        raise typer.Exit(code=1)
    return gate


@governance_app.command("status")
def status() -> None:
    """Show the governing charter, enforcement mode, and engaged kill-switch scopes."""
    gate = _gate()
    table = Table(title="Live agent governance")
    table.add_column("field")
    table.add_column("value")
    ident = gate.identity_summary()
    table.add_row("agent", gate.agent_name)
    table.add_row("principal", f"{ident['principal_id']} ({ident['role']})")
    table.add_row(
        "identity",
        "signed (exp " + ident.get("expires_at", "")[:19] + ")"
        if ident.get("signed")
        else "static scopes",
    )
    table.add_row("scopes", ", ".join(ident.get("scopes", [])))
    table.add_row("clearance", gate.sensitivity_ceiling.name)
    table.add_row("enforce", str(gate._enforce))
    table.add_row("antahkarana_live", str(gate._antahkarana_live))
    table.add_row("release", gate.release_fingerprint())
    table.add_row("kill switch", ", ".join(gate.kill_switch_scopes()) or "(none engaged)")
    try:
        from brain.kernel.network_policy import egress_allowlist

        table.add_row("egress allowlist", ", ".join(egress_allowlist()) or "(deny-by-default off)")
    except Exception:
        pass
    console.print(table)


@governance_app.command("charter")
def charter() -> None:
    """Print the versioned charter (allowed / denied intents)."""
    from brain.agent.governance import load_charter

    ch = load_charter("chat_agent")
    console.print_json(
        json.dumps(
            {
                "agent_name": ch.agent_name,
                "version": ch.version,
                "owner": ch.owner,
                "purpose": ch.purpose,
                "allowed_intents": ch.allowed_intents,
                "denied_intents": ch.denied_intents,
                "fingerprint": ch.fingerprint(),
            }
        )
    )


@governance_app.command("release")
def release() -> None:
    """Print the pinned release tuple (prompt / model / policy / tools / memory)."""
    gate = _gate()
    console.print_json(json.dumps(gate.release_versions()))


killswitch_app = typer.Typer(help="Break-glass kill switch (durable across processes).")
governance_app.add_typer(killswitch_app, name="killswitch")


@killswitch_app.command("engage")
def killswitch_engage(
    scope: str = typer.Argument("*", help="Tool id, agent name, or '*' for everything"),
    reason: str = typer.Option("", "--reason", help="Why the switch is engaged"),
) -> None:
    """Stop a scope now. ``*`` halts the whole agent."""
    gate = _gate()
    gate.engage_kill_switch(scope, reason=reason)
    console.print(f"[red]Kill switch engaged[/] for scope {scope!r}.")


@killswitch_app.command("release")
def killswitch_release(
    scope: str = typer.Argument("*", help="Scope to release"),
) -> None:
    """Disengage the kill switch for a scope."""
    gate = _gate()
    gate.disengage_kill_switch(scope)
    console.print(f"[green]Kill switch released[/] for scope {scope!r}.")


@killswitch_app.command("list")
def killswitch_list() -> None:
    """List engaged kill-switch scopes."""
    gate = _gate()
    scopes = gate.kill_switch_scopes()
    console.print(scopes or "(none engaged)")


@governance_app.command("retention")
def retention(
    days: int = typer.Option(
        None, "--days", help="Override policies.log_retention_days for this run"
    ),
    apply: bool = typer.Option(
        False, "--apply", help="Actually delete (default is a dry-run preview)"
    ),
) -> None:
    """Purge events / chat messages older than the retention window (control #14)."""
    from brain.config import get_settings
    from brain.state import EventLog

    settings = get_settings()
    window = days if days is not None else int(getattr(settings.policies, "log_retention_days", 0))
    if window <= 0:
        console.print(
            "[yellow]Retention disabled[/] (policies.log_retention_days = 0). "
            "Pass --days N to override."
        )
        raise typer.Exit(code=0)
    if not apply:
        console.print(
            f"[cyan]Dry run[/] — would delete events/messages older than {window} days. "
            "Re-run with --apply to delete."
        )
        raise typer.Exit(code=0)
    removed = EventLog(settings.paths.db_path).purge_older_than(window)
    console.print(
        f"[green]Purged[/] {removed['events']} events and "
        f"{removed['chat_messages']} chat messages older than {window} days."
    )


def register(app: typer.Typer) -> None:
    app.add_typer(governance_app, name="governance")
