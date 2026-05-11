"""sb reflect: What happened, what was learned, what should update.

Antahkarana-powered reflection workflow:
  1. Karma   — recent actions, lessons learned, open regrets, pending actions
  2. Chitta  — recent episodic memories, memory health
  3. Ahamkara — current self-model (themes, values, roles)
  4. Sankalpa — goal progress
  5. LLM     — synthesize reflection: what happened, patterns, suggested updates

With --apply, writes suggested updates back into Chitta and Karma.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import typer
from rich.panel import Panel

from brain.cli._factory import console, get_event_log, get_settings
from brain.cli._operator_context import gather_operator_context_snapshot
from brain.eval import generate_with_prompt
from brain.prompts import PromptStore

_PROMPT_STORE = PromptStore(allow_overrides=False)


def _get_db_path() -> str:
    return str(get_settings().paths.antahkarana_db_path)


def _build_stack():
    from brain.antahkarana.builder import build_stack

    return build_stack(_get_db_path())


# ---------------------------------------------------------------------------
# Gather reflection context
# ---------------------------------------------------------------------------


def _gather_reflection(stack, period_days: int = 1) -> dict:
    """Pull recent activity from all Antahkarana layers."""
    from brain.antahkarana.chitta.evals import ChittaEvalHarness
    from brain.antahkarana.contracts import LayerID

    ctx: dict = {
        "reflected_at": datetime.now(timezone.utc).isoformat(),
        "period_days": period_days,
    }

    # ── Karma: what happened ──
    karma = stack.get_handler(LayerID.KARMA)
    if karma:
        recent = karma.get_recent(limit=20)
        ctx["recent_actions"] = [
            {
                "action_id": e.action_id[:8],
                "type": e.action_type,
                "input": e.input_summary[:100],
                "output": (e.output_summary or "")[:100],
                "outcome": e.outcome,
                "confidence": e.confidence,
            }
            for e in recent
        ]
        lessons = karma.get_lessons()
        ctx["lessons_learned"] = [
            {"action": e.input_summary[:80], "lesson": e.lesson} for e in lessons[:10] if e.lesson
        ]
        regrets = karma.get_regrets(limit=5)
        ctx["open_regrets"] = [
            {
                "action": e.input_summary[:80],
                "lesson": e.lesson or "(no lesson recorded)",
                "purified": e.purified,
            }
            for e in regrets
        ]
        pending = karma.get_pending_actions(limit=10)
        ctx["pending_actions"] = [
            {"id": a.id[:8], "description": a.description, "status": a.status} for a in pending
        ]
        stats = karma.action_stats()
        ctx["karma_stats"] = stats

    # ── Chitta: memory state ──
    chitta = stack.get_handler(LayerID.CHITTA)
    if chitta:
        all_stats = chitta.stats()
        ctx["memory_stats"] = all_stats

        harness = ChittaEvalHarness(chitta)
        staleness = harness.eval_staleness()
        contradictions = harness.eval_contradictions()
        ctx["memory_health"] = {
            "total": staleness.total_memories,
            "stale_count": staleness.stale_count,
            "stale_rate": f"{staleness.stale_rate:.1%}",
            "avg_strength": round(staleness.avg_live_strength, 3),
            "strength_distribution": staleness.strength_histogram,
            "unresolved_tensions": contradictions.unresolved_tensions,
            "resolved_tensions": contradictions.resolved_tensions,
        }

        # Top tensions for reflection
        if contradictions.top_tensions:
            ctx["top_tensions"] = contradictions.top_tensions

    # ── Ahamkara: who am I right now ──
    ahamkara = stack.get_handler(LayerID.AHAMKARA)
    if ahamkara:
        model = ahamkara.self_model
        ctx["identity"] = {
            "name": model.name or "(not set)",
            "roles": [r.name for r in model.roles if r.active],
            "themes": model.current_themes,
            "values": model.values,
            "ambitions": model.long_term_ambitions,
        }

    # ── Sankalpa: goal progress ──
    sankalpa = stack.get_handler(LayerID.SANKALPA)
    if sankalpa:
        goals = sankalpa.active_goals()
        ctx["goals"] = [
            {
                "title": g.title,
                "progress": f"{g.progress:.0%}",
                "priority": g.priority,
                "deadline": g.deadline,
                "criteria": g.success_criteria[:3],
            }
            for g in goals
        ]

    # ── Operator execution state: commitments, approvals, stale loops ──
    try:
        ctx.update(
            gather_operator_context_snapshot(
                settings=get_settings(),
                project_limit=5,
                task_limit=10,
                meeting_limit=5,
                upcoming_days=1,
                upcoming_limit=5,
            )
        )
    except Exception:
        pass

    return ctx


# ---------------------------------------------------------------------------
# Deterministic render
# ---------------------------------------------------------------------------


def _render_deterministic(ctx: dict) -> str:
    """Render a structured reflection without LLM."""
    lines: list[str] = []

    # What happened
    actions = ctx.get("recent_actions", [])
    lines.append(f"WHAT HAPPENED ({len(actions)} actions)")
    if actions:
        outcome_counts: dict[str, int] = {}
        for a in actions:
            outcome_counts[a["outcome"]] = outcome_counts.get(a["outcome"], 0) + 1
        lines.append(f"  Outcomes: {', '.join(f'{k}={v}' for k, v in outcome_counts.items())}")
        for a in actions[:5]:
            lines.append(
                f"  {a['action_id']}  [{a['type']:12s}]  {a['outcome']:8s}  {a['input'][:60]}"
            )
    lines.append("")

    # What was learned
    lessons = ctx.get("lessons_learned", [])
    if lessons:
        lines.append(f"WHAT WAS LEARNED ({len(lessons)} lessons)")
        for ls in lessons[:5]:
            lines.append(f"  {ls['lesson'][:80]}")
        lines.append("")

    # Open regrets
    regrets = ctx.get("open_regrets", [])
    if regrets:
        lines.append(f"OPEN REGRETS ({len(regrets)})")
        for r in regrets:
            purified = " [purified]" if r.get("purified") else ""
            lines.append(f"  {r['action'][:40]} — {r['lesson'][:40]}{purified}")
        lines.append("")

    # Pending actions
    pending = ctx.get("pending_actions", [])
    if pending:
        lines.append(f"STILL PENDING ({len(pending)})")
        for p in pending[:5]:
            lines.append(f"  {p['id']}  {p['description'][:70]}")
        lines.append("")

    commitments = ctx.get("commitments", [])
    stale_commitments = ctx.get("stale_commitments", [])
    pending_governed = ctx.get("pending_governed_actions", [])
    denied_actions = ctx.get("recent_denied_actions", [])
    dormant_projects = ctx.get("dormant_projects", [])
    decision_watchlist = ctx.get("decision_watchlist", [])
    if (
        commitments
        or stale_commitments
        or pending_governed
        or denied_actions
        or dormant_projects
        or decision_watchlist
    ):
        lines.append("EXECUTION HEALTH")
        if commitments:
            lines.append(f"  Open commitments: {len(commitments)}")
        if stale_commitments:
            lines.append(f"  Stale commitments: {len(stale_commitments)}")
            for row in stale_commitments[:3]:
                lines.append(
                    f"    overdue {row['title'][:56]} ({row.get('days_overdue')}d, owner={row.get('owner') or '-'})"  # noqa: E501
                )
        if pending_governed:
            lines.append(f"  Pending approvals: {len(pending_governed)}")
        if denied_actions:
            lines.append(f"  Recent denials: {len(denied_actions)}")
            for row in denied_actions[:3]:
                lines.append(f"    denied {row['action_type']}: {row['title'][:56]}")
        if dormant_projects:
            lines.append(f"  Dormant projects: {len(dormant_projects)}")
            for row in dormant_projects[:3]:
                lag = row.get("days_since_latest_meeting")
                lag_text = f"{lag}d since meeting" if lag is not None else "no recent meeting"
                lines.append(f"    dormant {row['name']} ({lag_text})")
        if decision_watchlist:
            lines.append(f"  Decision watchlist: {len(decision_watchlist)}")
            for row in decision_watchlist[:3]:
                lines.append(
                    "    review "
                    f"{row['title'][:48]} "
                    f"(assessment={row.get('assessment')} stale={row.get('stale_commitment_count', 0)} "  # noqa: E501
                    f"pending={row.get('pending_action_count', 0)} denied={row.get('denied_action_count', 0)})"  # noqa: E501
                )
        lines.append("")

    # Goal progress
    goals = ctx.get("goals", [])
    if goals:
        lines.append(f"GOAL PROGRESS ({len(goals)} active)")
        for g in goals:
            bar = "#" * int(float(g["progress"].rstrip("%")) / 10) + "." * (
                10 - int(float(g["progress"].rstrip("%")) / 10)
            )
            lines.append(f"  [{bar}] {g['progress']:>4s}  {g['title']}")
        lines.append("")

    # Memory health
    mh = ctx.get("memory_health", {})
    if mh:
        lines.append("MEMORY HEALTH")
        lines.append(
            f"  {mh['total']} memories  |  stale: {mh['stale_rate']}  |  "
            f"tensions: {mh['unresolved_tensions']} unresolved"
        )
        if int(mh.get("stale_count", 0)) > 0:
            lines.append("  Suggestion: run sb antahkarana chitta-eval for details")
        lines.append("")

    # Tensions
    tensions = ctx.get("top_tensions", [])
    if tensions:
        lines.append("CONTRADICTIONS TO RESOLVE")
        for t in tensions:
            lines.append(f"  [{t['severity']:.2f}] {t['description'][:70]}")
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# LLM synthesis
# ---------------------------------------------------------------------------


def _synthesize_reflection(ctx: dict, provider, *, event_log) -> str:
    """Use LLM to synthesize a reflection."""
    context_json = json.dumps(ctx, indent=2, default=str)
    runtime = generate_with_prompt(
        provider,
        prompt_store=_PROMPT_STORE,
        prompt_id="reflect.brief",
        variables={"context_json": context_json},
        tools=[],
        request_text=f"Reflect on the last {ctx.get('period_days', 1)} day(s).",
        context_text=context_json,
        callsite="cli.reflect",
        session_id="reflect",
        trace_id="reflect",
        event_log=event_log,
    )
    return runtime.result.text


# ---------------------------------------------------------------------------
# Apply updates
# ---------------------------------------------------------------------------


def _apply_reflection(stack, ctx: dict) -> list[str]:
    """Store a reflection summary as a new episodic memory in Chitta."""
    from brain.antahkarana.contracts import LayerID

    applied: list[str] = []

    chitta = stack.get_handler(LayerID.CHITTA)
    if chitta:
        # Store the reflection itself as an episodic memory
        summary_parts = []
        for ls in ctx.get("lessons_learned", [])[:3]:
            if ls.get("lesson"):
                summary_parts.append(ls["lesson"])
        if summary_parts:
            content = "Reflection: " + " | ".join(summary_parts)
            chitta.store(
                content=content[:500],
                store_type="episodic",
                metadata={
                    "source": "sb_reflect",
                    "period_days": ctx.get("period_days", 1),
                    "reflected_at": ctx.get("reflected_at"),
                },
                importance=0.7,
            )
            applied.append(f"Stored reflection memory ({len(summary_parts)} lessons)")

    return applied


# ---------------------------------------------------------------------------
# CLI command
# ---------------------------------------------------------------------------


def register(app: typer.Typer) -> None:
    @app.command("reflect")
    def reflect(
        period: int = typer.Option(1, "--period", "-p", help="Look-back period in days"),
        apply: bool = typer.Option(
            False, "--apply", help="Write reflection insights back to Chitta"
        ),
        no_llm: bool = typer.Option(False, "--no-llm", help="Skip LLM; structured output only"),
        json_out: bool = typer.Option(False, "--json", help="Output raw context as JSON"),
    ) -> None:
        """Reflect: what happened, what was learned, what should update.

        Reviews recent actions, lessons, regrets, goal progress, and memory
        health, then suggests updates to memory, identity, and goals.

        Examples::

            sb reflect                # LLM-synthesized reflection
            sb reflect --period 7     # look back 7 days
            sb reflect --apply        # store reflection insights in Chitta
            sb reflect --no-llm       # deterministic structured output
        """
        settings = get_settings()
        event_log = get_event_log()

        with console.status("[bold green]Gathering reflection context from Antahkarana..."):
            stack = _build_stack()
            ctx = _gather_reflection(stack, period_days=period)

        if json_out:
            typer.echo(json.dumps(ctx, indent=2, default=str))
            return

        # LLM synthesis
        reflection_text = None
        if not no_llm:
            try:
                from brain.cli._helpers import _get_provider

                provider = _get_provider(settings)
                with console.status("[bold green]Synthesizing reflection..."):
                    reflection_text = _synthesize_reflection(
                        ctx,
                        provider,
                        event_log=event_log,
                    )
            except Exception:
                console.print(
                    "[yellow]No LLM available — falling back to structured output.[/yellow]"
                )

        if reflection_text is None:
            reflection_text = _render_deterministic(ctx)

        console.print(
            Panel(
                reflection_text,
                title="[bold]Reflection[/bold]",
                border_style="magenta",
            )
        )

        # Apply updates if requested
        if apply:
            applied = _apply_reflection(stack, ctx)
            if applied:
                for msg in applied:
                    console.print(f"  [green]{msg}[/green]")
            else:
                console.print("  [dim]Nothing to apply.[/dim]")

        console.print(
            "[dim]Next: sb today for tomorrow's priorities · sb decide for open questions[/dim]"
        )

        event_log.log_action(
            action_type="reflection",
            description=f"Reflection (period={period}d)",
            input_data={"period_days": period, "apply": apply, "no_llm": no_llm},
            output_data={
                "actions_reviewed": len(ctx.get("recent_actions", [])),
                "lessons": len(ctx.get("lessons_learned", [])),
                "regrets": len(ctx.get("open_regrets", [])),
                "goals": len(ctx.get("goals", [])),
                "applied": apply,
            },
        )
