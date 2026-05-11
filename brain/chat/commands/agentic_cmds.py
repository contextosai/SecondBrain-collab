"""Agentic REPL slash commands: /plan /run /why /context /trace /eval.

Each command class follows the SlashCommand protocol defined in base.py.

State is carried on ChatSessionState via _agentic_state dict stored in
``state.__dict__`` to avoid modifying the dataclass definition.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from rich.table import Table

from .base import CommandContext

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# State helpers (stored in state.__dict__ to avoid modifying ChatSessionState)
# ---------------------------------------------------------------------------

_STATE_KEY = "_agentic"


def _get_agentic_state(state: Any) -> dict:
    if not hasattr(state, _STATE_KEY):
        object.__setattr__(state, _STATE_KEY, {})
    return getattr(state, _STATE_KEY)


# ---------------------------------------------------------------------------
# /plan <goal>
# ---------------------------------------------------------------------------


class PlanCommand:
    name = "plan"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/plan  — Switch chat to read-only plan mode; /plan <goal> keeps legacy task planning"
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) < 2:
            repl = getattr(ctx, "repl", None)
            if repl is not None and hasattr(repl, "set_conversation_mode"):
                repl.set_conversation_mode(state, "plan")
            else:
                from brain.chat.commands.config import _refresh_system_prompt
                from brain.policies import PermissionMode

                state.conversation_mode = "plan"
                state.pending_apply_plan_id = None
                state.permission_mode = PermissionMode.PLAN
                ctx.tools.set_permission_mode(PermissionMode.PLAN)
                _refresh_system_prompt(state, ctx)
            ctx.console.print(
                "[green]Chat mode set to plan[/green] "
                "[dim](permission=plan, approval=read_only)[/dim]"
            )
            return False

        goal = " ".join(tokens[1:])
        ctx.console.print(f"[dim]Planning: {goal}[/dim]")

        try:
            from brain.cli._factory import get_event_log
            from brain.kernel.run_context import RunContext
            from brain.tasks.llm_planner import LLMPlanner

            run_ctx = RunContext.create(agent_name="agentic", intent=goal)
            planner = LLMPlanner(event_log=get_event_log())
            with ctx.console.status("[bold green]Generating plan..."):
                plan = planner.plan(goal, run_ctx)

            # Store plan for /run
            ag = _get_agentic_state(state)
            ag["last_plan"] = plan
            ag["last_goal"] = goal
            ag["last_run_ctx"] = run_ctx
            ag.pop("last_record", None)  # invalidate previous run

            table = Table(title=f"Plan: {goal[:60]}", show_lines=True)
            table.add_column("Step", style="cyan", no_wrap=True)
            table.add_column("Description", style="white")
            table.add_column("Tool", style="magenta")
            table.add_column("Depends On", style="dim")
            table.add_column("Criteria", style="green")
            for step in plan.steps:
                table.add_row(
                    step.step_id,
                    step.description[:60],
                    step.tool_id or "—",
                    ", ".join(step.depends_on) or "—",
                    step.success_criteria[:40] or "—",
                )
            ctx.console.print(table)
            ctx.console.print(
                f"[dim]plan_id={plan.plan_id} | steps={len(plan.steps)} | "
                f"max_iterations={plan.max_iterations}[/dim]"
            )
            ctx.console.print("[dim]Use /run to execute, or /why after /run to see critique.[/dim]")
        except Exception as exc:
            ctx.console.print(f"[red]/plan failed:[/red] {exc}")
        return False


# ---------------------------------------------------------------------------
# /apply [plan_id]
# ---------------------------------------------------------------------------


class ApplyCommand:
    name = "apply"
    aliases: tuple[str, ...] = ()
    help_text = "/apply [plan_id]  — Execute the latest or specified chat plan"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        repl = getattr(ctx, "repl", None)
        if repl is None or not hasattr(repl, "apply_plan_from_command"):
            ctx.console.print("[red]Apply is not available on this surface.[/red]")
            return False
        plan_id = tokens[1] if len(tokens) >= 2 else None
        repl.apply_plan_from_command(state, plan_id)
        return False


# ---------------------------------------------------------------------------
# /run
# ---------------------------------------------------------------------------


class RunCommand:
    name = "run"
    aliases: tuple[str, ...] = ()
    help_text = "/run  — Execute the last /plan result through the agentic executor"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        ag = _get_agentic_state(state)
        plan = ag.get("last_plan")
        goal = ag.get("last_goal", "")
        run_ctx = ag.get("last_run_ctx")

        if plan is None or run_ctx is None:
            ctx.console.print("[red]No plan to run.[/red] Use /plan <goal> first.")
            return False

        ctx.console.print(f"[dim]Executing plan ({len(plan.steps)} steps)...[/dim]")

        try:
            from brain.agent.agentic import AgenticRuntime
            from brain.cli._factory import get_event_log

            runtime = AgenticRuntime(event_log=get_event_log())
            with ctx.console.status("[bold green]Running..."):
                record = runtime.run(goal, run_ctx)

            ag["last_record"] = record

            # Artifacts table
            art_table = Table(title="Step Results", show_lines=True)
            art_table.add_column("Step", style="cyan", no_wrap=True)
            art_table.add_column("OK", style="green")
            art_table.add_column("Output", style="white")
            for art in record.artifacts:
                art_table.add_row(
                    art.step_id,
                    "✓" if art.ok else "✗",
                    (art.text_output or art.error or "")[:80],
                )
            ctx.console.print(art_table)

            # Quick critique summary
            crit = record.critique
            color = "green" if crit.passed else "red"
            ctx.console.print(
                f"[bold {color}]Critique: {'PASSED' if crit.passed else 'FAILED'}[/bold {color}] "
                f"| wall_ms={record.wall_ms}"
            )
            ctx.console.print("[dim]Use /why to see critique details.[/dim]")
        except Exception as exc:
            ctx.console.print(f"[red]/run failed:[/red] {exc}")
        return False


# ---------------------------------------------------------------------------
# /why
# ---------------------------------------------------------------------------


class WhyCommand:
    name = "why"
    aliases: tuple[str, ...] = ()
    help_text = "/why  — Show last Critique: passed/failed criteria + repair steps"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        ag = _get_agentic_state(state)
        record = ag.get("last_record")

        if record is None:
            ctx.console.print("[red]No run record.[/red] Use /plan and /run first.")
            return False

        crit = record.critique
        color = "green" if crit.passed else "red"
        ctx.console.print(
            f"[bold {color}]Critique: {'PASSED' if crit.passed else 'FAILED'}[/bold {color}]"
        )
        ctx.console.print(f"[dim]plan_id={crit.plan_id} | iterations={record.iterations}[/dim]")

        if crit.failures:
            ctx.console.print("\n[bold]Failures:[/bold]")
            for f in crit.failures:
                ctx.console.print(f"  [red]✗[/red] {f}")
        else:
            ctx.console.print("[green]All success criteria met.[/green]")

        if crit.repair_steps:
            ctx.console.print(f"\n[bold]Suggested repair steps ({len(crit.repair_steps)}):[/bold]")
            for step in crit.repair_steps:
                ctx.console.print(f"  [cyan]{step.step_id}[/cyan]: {step.description[:80]}")

        if record.final_answer:
            ctx.console.print(f"\n[bold]Final answer:[/bold]\n{record.final_answer}")
        return False


# ---------------------------------------------------------------------------
# /context
# ---------------------------------------------------------------------------


class ContextInspectCommand:
    name = "context"
    aliases: tuple[str, ...] = ()
    help_text = "/context  — Show what was injected into context (packs + token counts)"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"--full": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.context.compaction import estimate_message_tokens, estimate_messages_tokens

        full_mode = len(tokens) > 1 and tokens[1] == "--full"
        history = state.history or []
        token_est = estimate_messages_tokens(history)
        max_tokens = ctx.settings.context.max_tokens

        ctx.console.print(
            f"[bold]Context dump[/bold]  messages={len(history)}  tokens≈{token_est}/{max_tokens}"
        )

        if not history:
            ctx.console.print("[dim]History is empty.[/dim]")
        else:
            hist_table = Table(title="Conversation History")
            hist_table.add_column("#", style="dim", width=4)
            hist_table.add_column("Role", style="cyan", width=10)
            hist_table.add_column("Tokens", style="magenta", justify="right", width=7)
            hist_table.add_column("Content", style="white", overflow="fold")
            for i, msg in enumerate(history):
                role = msg.get("role", "?")
                content = msg.get("content", "")
                if not isinstance(content, str):
                    content = json.dumps(content)
                msg_tokens = estimate_message_tokens(msg)
                preview = (
                    content
                    if full_mode
                    else (content[:200] + "..." if len(content) > 200 else content)
                )
                preview = preview.replace("\n", " ↵ ")
                hist_table.add_row(str(i), role, str(msg_tokens), preview)
            ctx.console.print(hist_table)

        cp = getattr(state, "last_context_pack", None)
        if cp is None:
            ctx.console.print("[dim]No context pack from last turn.[/dim]")
            return False

        if not isinstance(cp, dict):
            ctx.console.print(f"[dim]Context pack (raw):[/dim] {cp}")
            return False

        table = Table(title="Last Context Pack", show_lines=False)
        table.add_column("Key", style="cyan")
        table.add_column("Value / Preview", style="white")

        for key, val in cp.items():
            if isinstance(val, dict):
                preview = str(val)[:80]
            elif isinstance(val, list):
                preview = f"[{len(val)} items] " + str(val[0])[:60] if val else "[]"
            else:
                preview = str(val)[:80]
            table.add_row(str(key), preview)

        ctx.console.print(table)

        # Try to show token estimate
        try:
            pseudo_msg = [{"role": "user", "content": str(cp)}]
            tokens_est = estimate_messages_tokens(pseudo_msg)
            ctx.console.print(f"[dim]Estimated tokens in context pack: ~{tokens_est:,}[/dim]")
        except Exception:
            pass
        return False


# ---------------------------------------------------------------------------
# /trace [run_id]
# ---------------------------------------------------------------------------


class TraceInspectCommand:
    name = "trace"
    aliases: tuple[str, ...] = ()
    help_text = "/trace [run_id]  — Show last run_id timeline (or specific run_id)"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        ag = _get_agentic_state(state)
        record = ag.get("last_record")

        # Determine run_id
        if len(tokens) >= 2:
            run_id = tokens[1]
        elif record is not None:
            run_id = record.run_id
        else:
            # Fall back to latest trace in event log
            try:
                from brain.obs import DecisionTraceStore

                store = DecisionTraceStore(ctx.settings.paths.db_path)
                rows = store.list(limit=1)
                if rows:
                    run_id = str(rows[0].get("trace_id", ""))
                else:
                    ctx.console.print("[dim]No traces found. Run /plan and /run first.[/dim]")
                    return False
            except Exception as exc:
                ctx.console.print(f"[red]/trace error:[/red] {exc}")
                return False

        ctx.console.print(f"[bold]Trace:[/bold] {run_id}")

        # Show agentic record summary if available
        if record is not None and record.run_id == run_id:
            ctx.console.print(
                f"[bold]Goal:[/bold] {record.goal}\n"
                f"[bold]Steps:[/bold] {len(record.plan.steps)}\n"
                f"[bold]Artifacts:[/bold] {len(record.artifacts)}\n"
                f"[bold]Critique:[/bold] {'PASSED' if record.critique.passed else 'FAILED'}\n"
                f"[bold]Wall ms:[/bold] {record.wall_ms}\n"
                f"[bold]Iterations:[/bold] {record.iterations}"
            )
            return False

        # Fall back to trace store correlation
        try:
            from brain.obs import DecisionTraceStore

            store = DecisionTraceStore(ctx.settings.paths.db_path)
            payload = store.get(run_id)
            if payload is not None:
                ctx.console.print(
                    f"[bold]Task graph:[/bold] {payload.get('task_graph_id')}\n"
                    f"[bold]Status:[/bold] {payload.get('status')}\n"
                    f"[bold]Started:[/bold] {payload.get('started_at')}\n"
                    f"[bold]Latency:[/bold] {payload.get('latency_ms')} ms"
                )
            else:
                ctx.console.print(f"[dim]No trace record found for {run_id}[/dim]")
        except Exception as exc:
            ctx.console.print(f"[red]/trace error:[/red] {exc}")
        return False


# ---------------------------------------------------------------------------
# /eval [suite]
# ---------------------------------------------------------------------------


class EvalCommand:
    name = "eval"
    aliases: tuple[str, ...] = ()
    help_text = "/eval [suite]  — Run eval suite inline (default: agentic)"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"agentic": None, "all": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        suite = tokens[1] if len(tokens) >= 2 else "agentic"
        ctx.console.print(f"[dim]Running eval suite: {suite}[/dim]")

        try:
            if suite == "agentic":
                from tests.evals.suite_agentic import run_suite

                with ctx.console.status("[bold green]Running 15 eval cases..."):
                    results = run_suite()
            else:
                ctx.console.print(f"[yellow]Unknown suite: {suite!r}. Available: agentic[/yellow]")
                return False

            passed = sum(1 for r in results if r.get("passed", False))
            total = len(results)
            color = "green" if passed == total else ("yellow" if passed > total // 2 else "red")

            table = Table(title=f"Eval Scorecard — {suite}", show_lines=False)
            table.add_column("Case", style="cyan")
            table.add_column("Passed", style="white")
            table.add_column("Reason", style="dim")
            table.add_column("Wall ms", style="blue")
            for r in results:
                p = r.get("passed", False)
                table.add_row(
                    r.get("case_id", "?"),
                    "[green]✓[/green]" if p else "[red]✗[/red]",
                    (r.get("reason") or "")[:60],
                    str(r.get("wall_ms", "")),
                )
            ctx.console.print(table)
            ctx.console.print(f"[bold {color}]{passed}/{total} passed[/bold {color}]")
        except Exception as exc:
            ctx.console.print(f"[red]/eval failed:[/red] {exc}")
        return False
