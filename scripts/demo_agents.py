#!/usr/bin/env python3
"""Demo script: three SecondBrain agents + traces + eval.

Shows MeetingCopilotAgent, MarketerAgent, and TravelAgent running through
the kernel, producing DecisionRecords and MeetingOutputs.

Usage:
    .venv/bin/python scripts/demo_agents.py
    # or via make:
    make demo
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# ── Ensure repo root is on path ───────────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

MEETING_TRANSCRIPT = """\
Alice: We need to finalize the Q1 roadmap by next Friday.
Bob: I'll prepare the technical spec document and share it by Wednesday.
Carol: We should review the OKRs — there's a risk that two objectives conflict.
Alice: Agreed. Bob, can you also check if the database migration is backward compatible?
Bob: Yes, I'll run the migration tests by Thursday. This is critical for the March release.
Carol: I'm worried about the timeline. Let's schedule a follow-up sync next Monday.
Alice: Good idea. I'll send the invite. Carol, please draft the stakeholder update.
"""

MARKETER_BRIEF = """\
Launch a summer travel credit card targeting millennials who travel 3+ times per year.
Focus on airport lounge access and zero forex fees. Budget: $500k. Timeline: Q2 2026.
Channels: social media, travel influencers, airport OOH.
"""


def demo_meeting():
    console.rule("[bold cyan]DEMO 1: MeetingCopilotAgent[/bold cyan]")
    from brain.meeting import run_meeting_copilot

    output = run_meeting_copilot(
        MEETING_TRANSCRIPT,
        title="Q1 Roadmap Planning",
        participants=["Alice", "Bob", "Carol"],
    )

    console.print(
        Panel(
            f"[bold]Meeting:[/bold] {output.meeting_title}\n"
            f"[bold]Trace ID:[/bold] {output.trace_id}\n"
            f"[bold]Run ID:[/bold] {output.run_id}\n"
            f"[bold]Latency:[/bold] {output.latency_ms:.1f} ms\n"
            f"[bold]Tools Used:[/bold] {output.tool_calls_made}\n"
            f"[bold]Context Packs:[/bold] {', '.join(output.context_packs_used)}",
            title="Meeting Copilot — Run Metadata",
            border_style="cyan",
        )
    )

    table = Table(title=f"Action Items ({output.action_count()} total)")
    table.add_column("Owner", style="cyan")
    table.add_column("Priority", style="yellow")
    table.add_column("Due", style="green")
    table.add_column("Description", style="white", max_width=60)
    for ai in output.action_items[:5]:
        table.add_row(ai.owner or "?", ai.priority.value, ai.due_date, ai.description[:80])
    console.print(table)

    if output.risks:
        risk_table = Table(title=f"Risks ({output.risk_count()} total)")
        risk_table.add_column("Level", style="red")
        risk_table.add_column("Description", style="white", max_width=80)
        for r in output.risks[:3]:
            risk_table.add_row(r.level.value, r.description[:100])
        console.print(risk_table)

    console.print(f"\n[bold]Summary:[/bold] {output.summary}\n")

    console.print("[bold]Decision Records:[/bold]")
    for dr in output.decision_records:
        console.print(
            f"  • [magenta]{dr['decision_key']}[/magenta] → {json.dumps(dr.get('output', {}))[:80]}"
        )

    return output


def demo_marketer():
    console.rule("[bold green]DEMO 2: MarketerAgent[/bold green]")
    from brain.marketing.orchestrator import run_marketer

    try:
        result = run_marketer(MARKETER_BRIEF)
        summary = result.to_summary()
        console.print(
            Panel(
                f"[bold]Campaign ID:[/bold] {result.campaign_id}\n"
                f"[bold]Run ID:[/bold] {result.run_id}\n"
                f"[bold]Mode:[/bold] {result.mode}\n"
                f"[bold]Channels:[/bold] {', '.join(str(c) for c in summary.get('channels', [])[:3]) or 'TBD'}\n"  # noqa: E501
                f"[bold]Guardrails:[/bold] {'PASS' if summary.get('guardrails_pass') else 'FAIL'}\n"
                f"[bold]Duration:[/bold] {result.duration_ms} ms",
                title="Marketer — Campaign Plan",
                border_style="green",
            )
        )
    except Exception as exc:
        console.print(f"[yellow]Marketer demo note: {exc}[/yellow]")

    return None


def demo_kernel():
    console.rule("[bold yellow]DEMO 3: Kernel Layer (RunContext + ToolExecutor)[/bold yellow]")
    from brain.kernel import (
        RunBudget,
        RunContext,
        SafetyMode,
        ToolExecutor,
        ToolPolicy,
        ToolRegistry,
    )
    from brain.kernel.contracts import SafetyClass

    # Build a small registry
    registry = ToolRegistry()
    registry.register_fn(
        tool_id="vault.read",
        name="Read Vault",
        fn=lambda path="": {"content": f"# Notes from {path}", "words": 42},
        safety_class=SafetyClass.READ_ONLY,
    )
    registry.register_fn(
        tool_id="web.search",
        name="Web Search",
        fn=lambda query="": {"results": [f"Result 1 for '{query}'", "Result 2"]},
        safety_class=SafetyClass.NETWORK,
    )

    # Normal mode — both tools work
    ctx = RunContext.create(
        agent_name="demo",
        intent="demonstrate kernel governance",
        budget=RunBudget(max_tool_calls=5),
    )
    executor = ToolExecutor(registry, ToolPolicy.normal())

    r1 = executor.execute(ctx, "vault.read", {"path": "notes/project.md"})
    r2 = executor.execute(ctx, "web.search", {"query": "Paris hotels 2026"})

    console.print(
        Panel(
            f"[bold]Trace ID:[/bold] {ctx.trace_id}\n"
            f"[bold]Run ID:[/bold] {ctx.run_id}\n"
            f"[bold]Agent:[/bold] {ctx.agent_name}\n"
            f"[bold]Safety Mode:[/bold] {ctx.safety_mode.value}\n"
            f"[bold]Tool calls used:[/bold] {ctx.budget.tool_calls_used}/{ctx.budget.max_tool_calls}",  # noqa: E501
            title="Kernel — Run Context",
            border_style="yellow",
        )
    )

    table = Table(title="Tool Results (Normal Mode)")
    table.add_column("Tool", style="cyan")
    table.add_column("Success", style="green")
    table.add_column("Latency ms", style="blue")
    table.add_column("Data preview", style="white")
    for r in [r1, r2]:
        table.add_row(
            r.tool_id,
            str(r.success),
            f"{r.latency_ms:.1f}",
            str(list(r.data.keys()))[:40] if r.success else r.error_message,
        )
    console.print(table)

    # Safe mode — web.search is denied
    ctx_safe = RunContext.create(
        agent_name="demo-safe",
        safety_mode=SafetyMode.SAFE,
        budget=RunBudget(max_tool_calls=5),
    )
    executor_safe = ToolExecutor(registry, ToolPolicy.safe_mode())
    r3 = executor_safe.execute(ctx_safe, "vault.read", {"path": "notes/safe.md"})
    r4 = executor_safe.execute(ctx_safe, "web.search", {"query": "test"})

    safe_table = Table(title="Tool Results (Safe Mode: network denied)")
    safe_table.add_column("Tool", style="cyan")
    safe_table.add_column("Success", style="green")
    safe_table.add_column("Error", style="red")
    for r in [r3, r4]:
        safe_table.add_row(r.tool_id, str(r.success), r.error_message or "-")
    console.print(safe_table)


def demo_traces():
    console.rule("[bold blue]DEMO 4: Traces (sb traces ...)[/bold blue]")
    console.print("""
[bold]Available trace commands (run in your shell):[/bold]

  [cyan]sb traces list[/cyan]             — list recent decision traces
  [cyan]sb traces show <trace_id>[/cyan]  — full trace: spans, tools, decisions, context packs
  [cyan]sb traces correlation[/cyan]      — correlate trace across event log + tool calls
  [cyan]sb traces coverage[/cyan]         — trace ID coverage stats
  [cyan]sb traces gate[/cyan]             — release gate recommendation from recent traces
  [cyan]sb traces ids[/cyan]              — list all known trace IDs

[dim]Example output of 'sb traces show' would include:
  Trace:      <trace_id>
  Task graph: <task_graph_id>
  Status:     success
  Started:    2026-02-28T12:00:00+00:00
  Latency:    142 ms
  Tool calls: 5
  Decisions:  2
[/dim]
""")


def demo_eval():
    console.rule("[bold magenta]DEMO 5: Eval (sb eval ...)[/bold magenta]")
    console.print("""
[bold]Available eval commands (run in your shell):[/bold]

  [cyan]sb eval run --suite core[/cyan]       — run core evaluation suite
  [cyan]sb eval run --suite marketer[/cyan]   — run marketer agent evals
  [cyan]sb eval scorecard[/cyan]              — show latest scorecard
  [cyan]sb eval release-gate[/cyan]           — check release readiness

[dim]  Or via pytest:
    make test-kernel        — kernel unit tests (100 tests, ~2s)
    make test-meeting       — MeetingCopilotAgent tests (31 tests, ~1s)
    make test-marketer      — MarketerAgent tests (51 tests, ~3s)
    make test               — full suite (excluding MCP/slow tests)
[/dim]
""")


if __name__ == "__main__":
    console.print(
        Panel.fit(
            "[bold]SecondBrain — SOTA Agent Demo[/bold]\n"
            "Three agents, kernel governance, traces & evals",
            border_style="white",
        )
    )

    meeting_output = demo_meeting()
    demo_marketer()
    demo_kernel()
    demo_traces()
    demo_eval()

    console.print(
        Panel.fit(
            "[bold green]Demo complete![/bold green]\n"
            "• MeetingCopilotAgent — transcript → actions + risks + decisions\n"
            "• MarketerAgent       — brief → campaign plan + guardrails\n"
            "• Kernel layer        — RunContext + ToolExecutor + SafetyMode\n"
            "• Traces              — sb traces show <trace_id>\n"
            "• Evals               — make test or sb eval run --suite core",
            border_style="green",
        )
    )
