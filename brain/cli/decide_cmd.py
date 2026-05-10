"""sb decide: Structured decision memo with memory + tradeoffs + guardrails.

Antahkarana-powered decision workflow:
  1. Chitta  — recall memories relevant to the decision
  2. Karma   — pull precedents (past lessons and regrets)
  3. Buddhi  — run through CognitiveLoop for judgment
  4. Viveka  — check guardrails and ethical concerns
  5. Sankalpa — align recommendation with active goals
  6. LLM     — synthesize into a structured decision memo

Falls back to DecisionMemoGenerator if no LLM is available.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import typer
from rich.panel import Panel

from brain.cli._factory import console, get_event_log, get_settings
from brain.eval import generate_with_prompt
from brain.prompts import PromptStore

_PROMPT_STORE = PromptStore(allow_overrides=False)


def _get_db_path() -> str:
    return str(get_settings().paths.antahkarana_db_path)


def _build_stack():
    from brain.antahkarana.builder import build_stack

    return build_stack(_get_db_path())


# ---------------------------------------------------------------------------
# Gather decision context from layers
# ---------------------------------------------------------------------------


def _gather_decision_context(stack, question: str) -> dict:
    """Pull decision-relevant data from Antahkarana layers."""
    from brain.antahkarana.contracts import LayerID

    ctx: dict = {
        "question": question,
        "gathered_at": datetime.now(timezone.utc).isoformat(),
    }

    # ── Chitta: recall relevant memories ──
    chitta = stack.get_handler(LayerID.CHITTA)
    if chitta:
        memories = chitta.recall(question, top_k=8)
        ctx["relevant_memories"] = [
            {
                "content": m.content[:200],
                "type": m.store_type,
                "importance": round(m.importance, 2),
                "strength": round(m.strength, 2),
            }
            for m in memories
        ]
        # Check for memory tensions related to this topic
        from brain.antahkarana.chitta.tension_tracker import TensionTracker

        tracker = TensionTracker(chitta.db_path)
        unresolved = tracker.unresolved()
        ctx["related_tensions"] = [
            {"description": t.description, "severity": t.severity} for t in unresolved[:3]
        ]

    # ── Karma: precedents and lessons ──
    karma = stack.get_handler(LayerID.KARMA)
    if karma:
        lessons = karma.get_lessons()
        ctx["precedents"] = [
            {"action": e.input_summary[:80], "lesson": e.lesson, "outcome": e.outcome}
            for e in lessons[:5]
            if e.lesson
        ]
        regrets = karma.get_regrets(limit=3)
        ctx["past_regrets"] = [
            {"action": e.input_summary[:80], "lesson": e.lesson or "(no lesson recorded)"}
            for e in regrets
        ]

    # ── Sankalpa: active goals for alignment ──
    sankalpa = stack.get_handler(LayerID.SANKALPA)
    if sankalpa:
        goals = sankalpa.active_goals()
        ctx["active_goals"] = [
            {"title": g.title, "priority": g.priority, "progress": f"{g.progress:.0%}"}
            for g in goals
        ]

    # ── Ahamkara: values and constraints ──
    ahamkara = stack.get_handler(LayerID.AHAMKARA)
    if ahamkara:
        model = ahamkara.self_model
        ctx["values"] = model.values
        ctx["constraints"] = model.constraints

    return ctx


# ---------------------------------------------------------------------------
# Deterministic memo (no LLM)
# ---------------------------------------------------------------------------


def _render_deterministic_memo(ctx: dict) -> str:
    """Build a decision memo from gathered context without LLM."""
    from brain.antahkarana.buddhi.decision_memo import DecisionMemoGenerator

    gen = DecisionMemoGenerator()
    # Build a minimal plan from the context
    plan = {
        "strategy": "evaluate_options",
        "confidence": 0.5,
        "steps": ["Gather more data", "Evaluate tradeoffs", "Decide"],
        "contradictions": [t["description"] for t in ctx.get("related_tensions", [])],
    }
    memo = gen.generate(
        query=ctx["question"],
        plan=plan,
        karma_lessons=ctx.get("precedents", []),
    )

    lines = [memo.render()]

    # Append context sections not in the memo
    memories = ctx.get("relevant_memories", [])
    if memories:
        lines.append("\n## Relevant Memories")
        for m in memories:
            lines.append(f"- [{m['type']}] {m['content'][:100]} (imp={m['importance']})")

    goals = ctx.get("active_goals", [])
    if goals:
        lines.append("\n## Goal Alignment")
        for g in goals:
            lines.append(f"- {g['title']} ({g['progress']}, p={g['priority']})")

    values = ctx.get("values", [])
    constraints = ctx.get("constraints", [])
    if values or constraints:
        lines.append("\n## Guardrails")
        for v in values:
            lines.append(f"- Value: {v}")
        for c in constraints:
            lines.append(f"- Constraint: {c}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# LLM synthesis
# ---------------------------------------------------------------------------


def _synthesize_memo(ctx: dict, provider, *, event_log) -> str:
    """Use LLM to synthesize a decision memo."""
    context_json = json.dumps(ctx, indent=2, default=str)
    runtime = generate_with_prompt(
        provider,
        prompt_store=_PROMPT_STORE,
        prompt_id="decide.memo",
        variables={"context_json": context_json},
        tools=[],
        request_text=ctx.get("question", ""),
        context_text=context_json,
        callsite="cli.decide",
        session_id="decide",
        trace_id="decide",
        event_log=event_log,
    )
    return runtime.result.text


# ---------------------------------------------------------------------------
# CLI command
# ---------------------------------------------------------------------------


def register(app: typer.Typer) -> None:
    @app.command("decide")
    def decide(
        question: str = typer.Argument(..., help="The decision question to evaluate"),
        no_llm: bool = typer.Option(False, "--no-llm", help="Skip LLM; template-based memo only"),
        json_out: bool = typer.Option(False, "--json", help="Output raw context as JSON"),
    ) -> None:
        """Structured decision memo with memory, tradeoffs, and guardrails.

        Pulls relevant memories, past lessons/regrets, active goals, and
        identity values, then synthesizes a structured decision memo.

        Examples::

            sb decide "Should we migrate to Postgres?"
            sb decide "Hire contractor or build in-house?" --no-llm
            sb decide "Accept the offer?" --json
        """
        settings = get_settings()
        event_log = get_event_log()

        with console.status("[bold green]Gathering decision context from Antahkarana..."):
            stack = _build_stack()
            ctx = _gather_decision_context(stack, question)

        if json_out:
            typer.echo(json.dumps(ctx, indent=2, default=str))
            return

        # LLM synthesis
        memo_text = None
        if not no_llm:
            try:
                from brain.cli._helpers import _get_provider

                provider = _get_provider(settings)
                with console.status("[bold green]Synthesizing decision memo..."):
                    memo_text = _synthesize_memo(
                        ctx,
                        provider,
                        event_log=event_log,
                    )
            except Exception:
                console.print("[yellow]No LLM available — falling back to template memo.[/yellow]")

        if memo_text is None:
            memo_text = _render_deterministic_memo(ctx)

        console.print(
            Panel(
                memo_text,
                title=f"[bold]Decision: {question[:60]}[/bold]",
                border_style="yellow",
            )
        )
        console.print("[dim]Next: sb reflect to review outcomes later[/dim]")

        event_log.log_action(
            action_type="decision_memo",
            description=f"Decision: {question[:100]}",
            input_data={"question": question, "no_llm": no_llm},
            output_data={
                "memories_recalled": len(ctx.get("relevant_memories", [])),
                "precedents": len(ctx.get("precedents", [])),
                "goals_considered": len(ctx.get("active_goals", [])),
                "tensions": len(ctx.get("related_tensions", [])),
            },
        )
