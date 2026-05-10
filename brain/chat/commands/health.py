"""``/health`` — live operator health snapshot for ``sb chat``."""

from __future__ import annotations

from typing import Any

from rich.table import Table

from .base import CommandContext


class HealthCommand:
    """Show and resolve the interactive chat health gate."""

    name = "health"
    aliases: tuple[str, ...] = ()
    help_text = "/health [status|risks|policy|approve|deny|resume|observe|json]"
    group = "debug"
    description = "Show enforced chat health policy, risk flags, and recovery state"
    example = "/health risks"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "status": None,
            "risks": None,
            "policy": None,
            "approve": None,
            "deny": None,
            "resume": None,
            "observe": None,
            "json": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        monitor = getattr(ctx, "health_monitor", None)
        transport = getattr(ctx, "transport", None)
        if monitor is None:
            ctx.console.print("[dim]Chat health monitor is not wired.[/dim]")
            return False
        sub = tokens[1].lower() if len(tokens) > 1 else "status"

        if sub == "approve":
            ok, message = monitor.resolve_pending(approve=True)
            if ok:
                state.health_label = monitor.status_label()
                ctx.console.print(f"[green]{message}[/green]")
            else:
                ctx.console.print(f"[yellow]{message}[/yellow]")
            return False
        if sub == "deny":
            ok, message = monitor.resolve_pending(approve=False)
            if ok:
                state.health_label = monitor.status_label()
                ctx.console.print(f"[green]{message}[/green]")
            else:
                ctx.console.print(f"[yellow]{message}[/yellow]")
            return False
        if sub == "resume":
            evaluation = monitor.resume_once(state, transport)
            state.health_label = monitor.status_label()
            ctx.console.print(
                "[green]Health gate resumed once.[/green] "
                f"Current risk fingerprint: {evaluation.fingerprint or 'none'}"
            )
            return False
        if sub == "observe":
            monitor.set_observe_only()
            state.health_label = monitor.status_label()
            ctx.console.print(
                "[yellow]Health policy set to observe-only for this session.[/yellow]"
            )
            return False

        snapshot = monitor.snapshot(state, transport)
        state.health_label = monitor.status_label()
        if sub == "json":
            ctx.print_json(snapshot)
        elif sub == "risks":
            self._show_risks(snapshot, ctx)
        elif sub == "policy":
            self._show_policy(snapshot, ctx)
        else:
            self._show_status(snapshot, ctx)
        return False

    def _show_status(self, snapshot: dict[str, Any], ctx: CommandContext) -> None:
        t = Table(title="Chat Health Snapshot", show_header=False)
        t.add_column("Metric", style="cyan")
        t.add_column("Value")
        t.add_row("Status", str(snapshot.get("status", "")))
        t.add_row("Score", f"{snapshot.get('score', 0)}/100")
        t.add_row("Summary", str(snapshot.get("summary", "")))
        budget = snapshot.get("budget") or {}
        t.add_row("Runtime", f"{budget.get('runtime_minutes', 0)} min")
        t.add_row("Tokens", f"{budget.get('total_tokens', 0):,}")
        cost = budget.get("cost_usd")
        t.add_row("Cost", "n/a" if cost is None else f"${float(cost):.4f}")
        t.add_row("Context", f"{budget.get('context_usage_pct', 0)}%")
        t.add_row("Failed tools", str(budget.get("failed_tool_calls", 0)))
        approvals = snapshot.get("approvals") or {}
        if approvals.get("request_id"):
            t.add_row("Approval", str(approvals.get("request_id")))
        recovery = snapshot.get("recovery") or {}
        t.add_row("Recovery", str(recovery.get("hint", "")))
        ctx.console.print(t)
        if snapshot.get("risk_flags"):
            ctx.console.print("[dim]Use /health risks for details.[/dim]")

    def _show_risks(self, snapshot: dict[str, Any], ctx: CommandContext) -> None:
        risks = list(snapshot.get("risk_flags") or [])
        if not risks:
            ctx.console.print("[green]No active health risk flags.[/green]")
            return
        t = Table(title="Chat Health Risks")
        t.add_column("Code", style="cyan")
        t.add_column("Severity")
        t.add_column("Value", justify="right")
        t.add_column("Threshold", justify="right")
        t.add_column("Detail")
        for risk in risks:
            t.add_row(
                str(risk.get("code", "")),
                str(risk.get("severity", "")),
                str(risk.get("value", "")),
                str(risk.get("threshold", "")),
                str(risk.get("detail", "")),
            )
        ctx.console.print(t)

    def _show_policy(self, snapshot: dict[str, Any], ctx: CommandContext) -> None:
        policy = (snapshot.get("policy") or {}).get("health") or {}
        t = Table(title="Chat Health Policy", show_header=False)
        t.add_column("Field", style="cyan")
        t.add_column("Value")
        for key in [
            "enabled",
            "action",
            "min_score",
            "max_runtime_minutes",
            "max_total_tokens",
            "max_cost_usd",
            "max_context_usage_pct",
            "max_failed_tool_calls",
            "max_loop_warnings",
            "max_repeated_plan_events",
            "max_tool_latency_ms",
            "max_turns_without_evidence",
        ]:
            t.add_row(key, str(policy.get(key)))
        ctx.console.print(t)
