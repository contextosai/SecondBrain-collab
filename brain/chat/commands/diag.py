"""``/diag`` — session diagnostics for `sb chat`.

Sub-commands::

    /diag           — show session health summary
    /diag turns     — recent turn journal (latency, phase, abort reason)
    /diag retries   — turns with fallback/degradation
    /diag tools     — per-tool call stats (latency, failure rate)
    /diag stalls    — turns with transport warnings (suspected stalls)

Requires :class:`brain.chat.transport.ChatTransport` to be wired in by
the REPL (stored as ``ctx.transport``).  If not present, shows a hint.
"""

from __future__ import annotations

from typing import Any

from rich.table import Table

from .base import CommandContext


class DiagCommand:
    """``/diag`` — session health diagnostics."""

    name = "diag"
    aliases: tuple[str, ...] = ("doctor",)
    help_text = "/diag [turns|retries|tools|stalls]"
    group = "debug"
    description = "Show session health diagnostics (fallbacks, stalls, tool stats)"
    example = "/diag retries"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"turns": None, "retries": None, "tools": None, "stalls": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        transport = getattr(ctx, "transport", None)
        if transport is None or not hasattr(transport, "journal"):
            ctx.console.print(
                "[dim]Transport layer not wired — /diag requires ChatTransport (sb chat >= 2026-04).[/dim]"  # noqa: E501
            )
            return False

        journal = transport.journal
        sub = tokens[1].lower() if len(tokens) > 1 else ""

        if sub == "turns":
            self._show_turns(journal, ctx)
        elif sub == "retries":
            self._show_retries(journal, ctx)
        elif sub == "tools":
            self._show_tools(journal, ctx)
        elif sub == "stalls":
            self._show_stalls(journal, ctx)
        else:
            self._show_summary(journal, ctx)

        return False

    # ------------------------------------------------------------------

    def _show_summary(self, journal: Any, ctx: CommandContext) -> None:
        summary = journal.query_summary()
        if not summary:
            ctx.console.print("[dim]No turn journal data yet.[/dim]")
            return

        t = Table(title="Session health summary", show_header=False)
        t.add_column("Metric", style="cyan")
        t.add_column("Value")

        rows = [
            ("Total turns", str(summary.get("total_turns", 0))),
            ("Degraded / fallback", str(summary.get("degraded_turns", 0))),
            ("Aborted turns", str(summary.get("aborted_turns", 0))),
            ("Stall warnings", str(summary.get("stall_turns", 0))),
            ("Avg latency", f"{summary.get('avg_latency_ms', 0):,} ms"),
            ("Total input tokens", f"{summary.get('total_input_tokens', 0):,}"),
            ("Total output tokens", f"{summary.get('total_output_tokens', 0):,}"),
        ]
        for k, v in rows:
            t.add_row(k, v)
        ctx.console.print(t)
        ctx.console.print("[dim]Use /diag turns|retries|tools|stalls for details.[/dim]")

    def _show_turns(self, journal: Any, ctx: CommandContext) -> None:
        turns = journal.query_recent(limit=15)
        if not turns:
            ctx.console.print("[dim]No turn journal data yet.[/dim]")
            return

        t = Table(title="Recent turns (newest first)")
        t.add_column("turn_id", style="dim", max_width=10)
        t.add_column("provider", style="cyan")
        t.add_column("model", style="cyan")
        t.add_column("latency", justify="right")
        t.add_column("tokens in/out", justify="right")
        t.add_column("result", style="white")
        t.add_column("created_at", style="dim", max_width=20)

        for row in turns:
            turn_short = (row.get("turn_id") or "")[:8]
            provider = row.get("provider", "") or ""
            model = row.get("model_actual") or row.get("model_requested") or ""
            latency = f"{row.get('latency_ms', 0):,}ms"
            tok = f"{row.get('input_tokens', 0):,}/{row.get('output_tokens', 0):,}"
            reason = row.get("terminal_reason") or ""
            if row.get("abort_reason"):
                reason = f"[red]abort: {(row['abort_reason'] or '')[:20]}[/red]"
            elif row.get("degraded"):
                reason = "[yellow]fallback[/yellow]"
            created = (row.get("created_at") or "")[:19]
            t.add_row(turn_short, provider, model, latency, tok, reason, created)

        ctx.console.print(t)

    def _show_retries(self, journal: Any, ctx: CommandContext) -> None:
        rows = journal.query_degraded(limit=20)
        if not rows:
            ctx.console.print("[dim]No fallback/degradation events in journal.[/dim]")
            return

        t = Table(title="Fallback / degraded turns")
        t.add_column("turn_id", style="dim", max_width=10)
        t.add_column("primary", style="cyan")
        t.add_column("actual", style="yellow")
        t.add_column("fallback_reason", style="white")
        t.add_column("abort_reason", style="red")
        t.add_column("created_at", style="dim", max_width=20)

        for row in rows:
            turn_short = (row.get("turn_id") or "")[:8]
            provider = row.get("provider", "") or ""
            actual = row.get("model_actual") or ""
            fb = row.get("fallback_reason") or ""
            ab = row.get("abort_reason") or ""
            created = (row.get("created_at") or "")[:19]
            t.add_row(turn_short, provider, actual, fb[:40], ab[:30], created)

        ctx.console.print(t)

    def _show_tools(self, journal: Any, ctx: CommandContext) -> None:
        stats = journal.query_tool_stats()
        if not stats:
            ctx.console.print("[dim]No tool call data in journal yet.[/dim]")
            return

        t = Table(title="Tool call statistics")
        t.add_column("Tool", style="cyan")
        t.add_column("Calls", justify="right")
        t.add_column("Failures", justify="right", style="red")
        t.add_column("Failure %", justify="right")
        t.add_column("Avg latency", justify="right")

        sorted_tools = sorted(stats.items(), key=lambda x: -x[1]["calls"])
        for name, s in sorted_tools:
            calls = s["calls"]
            failures = s["failures"]
            pct = f"{100 * failures // calls}%" if calls else "—"
            avg_lat = f"{s['avg_latency_ms']:,}ms"
            t.add_row(name, str(calls), str(failures), pct, avg_lat)

        ctx.console.print(t)

    def _show_stalls(self, journal: Any, ctx: CommandContext) -> None:
        rows = journal.query_stalls(limit=20)
        if not rows:
            ctx.console.print("[dim]No stall warnings in journal.[/dim]")
            return

        t = Table(title="Turns with transport warnings")
        t.add_column("turn_id", style="dim", max_width=10)
        t.add_column("provider", style="cyan")
        t.add_column("latency", justify="right")
        t.add_column("warnings", style="yellow")
        t.add_column("created_at", style="dim", max_width=20)

        for row in rows:
            turn_short = (row.get("turn_id") or "")[:8]
            provider = row.get("provider", "") or ""
            latency = f"{row.get('latency_ms', 0):,}ms"
            warnings = row.get("transport_warnings_json") or []
            warn_str = "; ".join(
                w.get("type", "?") + f"({w.get('detail', '')[:25]})" for w in warnings[:3]
            )
            created = (row.get("created_at") or "")[:19]
            t.add_row(turn_short, provider, latency, warn_str[:60], created)

        ctx.console.print(t)
