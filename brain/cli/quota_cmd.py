"""``sb quota`` — token, cost, and context quota inspection."""

from __future__ import annotations

import json

import typer
from rich.table import Table

from brain.chat.session_store import SessionStore
from brain.cli._factory import _ensure_initialized, console, get_event_log
from brain.runtime.quota import QuotaLedger, QuotaManager, QuotaPolicy


def _policy_from_settings(settings: object) -> QuotaPolicy:
    runtime = getattr(settings, "runtime", None)
    quota = getattr(runtime, "quota", None)
    if quota is not None and hasattr(quota, "model_dump"):
        return QuotaPolicy.model_validate(quota.model_dump(mode="python"))
    return QuotaPolicy()


def register(app: typer.Typer) -> None:
    quota_app = typer.Typer(help="Token, cost, and context quota diagnostics.")
    app.add_typer(quota_app, name="quota")

    @quota_app.command("status")
    def quota_status(
        session_id: str = typer.Option(..., "--session", "-s", help="Session id to inspect."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Show quota usage and current enforcement decision for a session."""

        settings = _ensure_initialized()
        session_store = SessionStore(get_event_log())
        events = session_store.list_events(session_id, limit=1000)
        policy = _policy_from_settings(settings)
        ledger = QuotaLedger.from_events(events, session_id=session_id)
        decision = QuotaManager(policy).evaluate(ledger, stage="quota_status")
        payload = {
            "session_id": session_id,
            "policy": policy.model_dump(mode="json", exclude_none=True),
            "ledger": ledger.model_dump(mode="json", exclude_none=True),
            "budget": ledger.budget_payload(policy),
            "decision": decision.to_payload(),
            "event_count": len(events),
        }
        if json_out:
            console.print(json.dumps(payload, indent=2, sort_keys=True))
            return

        usage = payload["budget"]
        table = Table(title=f"Quota Status: {session_id}")
        table.add_column("Metric")
        table.add_column("Value", justify="right")
        table.add_row("Decision", str(decision.status))
        table.add_row("Total tokens", f"{int(usage.get('total_tokens') or 0):,}")
        table.add_row("Input tokens", f"{int(usage.get('input_tokens') or 0):,}")
        table.add_row("Output tokens", f"{int(usage.get('output_tokens') or 0):,}")
        table.add_row("Cache read", f"{int(usage.get('cache_read_tokens') or 0):,}")
        table.add_row("Cache write", f"{int(usage.get('cache_creation_tokens') or 0):,}")
        cost = usage.get("cost_usd") or usage.get("estimated_cost_usd")
        table.add_row("Estimated cost", f"${float(cost or 0.0):.4f}")
        context_pct = usage.get("context_usage_pct")
        table.add_row(
            "Context usage",
            f"{float(context_pct):.1f}%" if context_pct is not None else "unknown",
        )
        table.add_row("Events inspected", f"{len(events):,}")
        console.print(table)
        if decision.breaches:
            console.print("[bold red]Breaches[/bold red]")
            for breach in decision.breaches:
                console.print(f"- {breach.get('code')}: {breach.get('detail')}")
        elif decision.warnings:
            console.print("[yellow]Warnings[/yellow]")
            for warning in decision.warnings:
                console.print(f"- {warning.get('code')}: {warning.get('detail')}")
