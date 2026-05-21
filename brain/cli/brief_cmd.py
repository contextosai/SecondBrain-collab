"""sb brief: Ask My Life — Antahkarana-powered briefing for any moment.

Agentic flow
------------
1. Antahkarana pre-processing (runtime responsibilities: perception ->
   attention -> memory recall -> reasoning -> policy gate)
2. Vault retrieval   (hybrid search over notes/docs/decision log)
3. Apple enrichment  (local Apple Mail/Calendar/Reminders — no cloud needed)
4. LLM synthesis     (90s briefing + 7 questions + gaps — one screen)
5. Antahkarana post-processing (Karma -> Chitta -> Witness/Sakshi)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import typer
from rich.markup import escape as rich_escape
from rich.panel import Panel

from brain.ask_my_life import AntahkaranaBriefingBridge, BriefingPack
from brain.cli._factory import (
    console,
    get_event_log,
    get_retriever,
)
from brain.cli._helpers import _get_provider
from brain.config import get_settings
from brain.context_packs import ContextPackService

# ── Name extraction heuristic ─────────────────────────────────────────

_WITH_PERSON_RE = re.compile(
    r"\b(?:call|meeting|chat|talk|sync|catch[- ]?up|interview)\s+(?:with\s+)?([A-Z][a-z]+(?: [A-Z][a-z]+)?)",  # noqa: E501
    re.IGNORECASE,
)


def _extract_person_name(prompt: str) -> str:
    """Heuristically extract a person name from the moment prompt."""
    m = _WITH_PERSON_RE.search(prompt)
    if m:
        return m.group(1).strip()
    return ""


# ── Renderer ─────────────────────────────────────────────────────────


def _render_one_screen(brief: BriefingPack, *, show_layers: bool = False) -> str:
    """Render briefing for one screen: who, last time, pending, questions, trust."""
    lines = []

    # Live source badges
    if brief.live_sources:
        badges = []
        for src in brief.live_sources:
            if src.available and src.items_fetched > 0:
                badges.append(
                    f"[green]●[/green] {rich_escape(src.label)} ({src.items_fetched} items)"
                )
            elif src.available:
                badges.append(f"[yellow]○[/yellow] {rich_escape(src.label)} (no results)")
            else:
                badges.append(f"[dim]✕ {rich_escape(src.label)} (unavailable)[/dim]")
        lines.append("[dim]Live sources: " + "  ".join(badges) + "[/dim]")
        lines.append("")

    # Cognitive confidence badge
    cog = brief.cognitive
    if cog.trace_id:
        conf_color = (
            "green" if cog.confidence >= 0.6 else "yellow" if cog.confidence >= 0.3 else "dim"
        )
        lines.append(
            f"[dim]Antahkarana: [{conf_color}]confidence={cog.confidence:.2f}[/{conf_color}]"
            f" | salience={cog.salience_score:.2f}"
            f" | strategy={rich_escape(cog.strategy or 'n/a')}"
            f" | impressions={cog.impression_count}[/dim]"
        )
        lines.append("")

    if brief.who:
        lines.append(f"[bold]Who / What:[/bold] {rich_escape(brief.who)}")
        lines.append("")

    lines.append("[bold]90-second briefing[/bold]")
    lines.append(rich_escape(brief.summary_90s or "(No summary generated.)"))
    lines.append("")

    if brief.last_interactions:
        lines.append("[bold]Last interactions[/bold]")
        for i, pt in enumerate(brief.last_interactions[:3], 1):
            anchor = f" ({rich_escape(pt.source_anchor)})" if pt.source_anchor else ""
            lines.append(f"  {i}. {rich_escape(pt.when)}: {rich_escape(pt.summary)}{anchor}")
        lines.append("")

    if brief.decisions:
        lines.append("[bold]Decisions[/bold]")
        for d in brief.decisions[:5]:
            lines.append(f"  • {rich_escape(d)}")
        lines.append("")

    if brief.open_loops:
        lines.append("[bold]Open loops[/bold]")
        for o in brief.open_loops[:5]:
            lines.append(f"  • {rich_escape(o)}")
        lines.append("")

    if brief.risks:
        lines.append("[bold]Risks / follow-ups[/bold]")
        for r in brief.risks[:5]:
            lines.append(f"  • {rich_escape(r)}")
        lines.append("")

    lines.append("[bold]Questions to ask[/bold]")
    for i, q in enumerate(brief.suggested_questions, 1):
        tag = ""
        if q.ask_if_missing:
            tag = " [dim](I couldn't find this—ask to fill the gap)[/dim]"
        elif q.source_anchor:
            tag = f" [dim]({rich_escape(q.source_anchor)})[/dim]"
        door = f" \\[{rich_escape(q.door_type)}]" if q.door_type != "unknown" else ""
        conf_color = {"high": "green", "medium": "yellow", "low": "dim"}.get(q.confidence, "dim")
        lines.append(
            f"  {i}. {rich_escape(q.question)} "
            f"[{conf_color}]({q.confidence})[/{conf_color}]{door}{tag}"
        )
    lines.append("")

    if brief.gaps:
        lines.append("[bold]Couldn't find in your notes — ask these[/bold]")
        for g in brief.gaps:
            lines.append(f"  • [italic]{rich_escape(g.suggested_question)}[/italic]")
            lines.append(f"    [dim]{rich_escape(g.reason)}[/dim]")
        lines.append("")

    if brief.citations:
        lines.append("[bold]Sources[/bold]")
        lines.append("  " + ", ".join(rich_escape(a) for a in brief.citations[:15]))
        if len(brief.citations) > 15:
            lines.append(f"  [dim]… and {len(brief.citations) - 15} more[/dim]")

    # ── Show cognitive layers detail ─────────────────────────────
    if show_layers and cog.trace_id:
        lines.append("")
        lines.append("[bold]Antahkarana Layer Detail[/bold]")
        if cog.memory_recalled:
            lines.append("  [dim]Recalled memories:[/dim]")
            for mem in cog.memory_recalled[:5]:
                lines.append(f"    - {rich_escape(mem[:120])}")
        if cog.goal_alignment:
            lines.append("  [dim]Goal alignment:[/dim]")
            for g in cog.goal_alignment[:3]:
                title = g.get("title", str(g)) if isinstance(g, dict) else str(g)
                lines.append(f"    - {rich_escape(str(title)[:100])}")
        if cog.identity_context:
            lines.append(f"  [dim]Identity: {rich_escape(str(cog.identity_context)[:200])}[/dim]")
        if cog.ethics_verdict:
            lines.append(f"  [dim]Ethics: {rich_escape(str(cog.ethics_verdict)[:200])}[/dim]")
        if cog.karma_id:
            lines.append(f"  [dim]Karma ID: {rich_escape(cog.karma_id)}[/dim]")
        if cog.atman_report:
            lines.append(f"  [dim]Witness/Sakshi: {rich_escape(str(cog.atman_report)[:200])}[/dim]")

    return "\n".join(lines)


# ── CLI command ───────────────────────────────────────────────────────


def register(app: typer.Typer) -> None:
    @app.command("brief")
    def brief(
        moment_prompt: str = typer.Argument(
            ...,
            help='Moment prompt, e.g. "I have a call with Alice in 10 minutes"',
        ),
        questions: int = typer.Option(
            7, "--questions", "-q", help="Number of questions to suggest"
        ),
        top_k: int = typer.Option(
            None, "--top-k", "-k", help="Retrieval chunks (default from config)"
        ),
        no_llm: bool = typer.Option(
            False, "--no-llm", help="Skip LLM; show only retrieval context"
        ),
        no_apple: bool = typer.Option(
            False, "--no-apple", help="Disable Apple Mail/Calendar enrichment"
        ),
        show_layers: bool = typer.Option(
            False, "--show-layers", help="Show Antahkarana layer detail in output"
        ),
        trace: bool = typer.Option(
            False, "--trace", help="Include full cognitive trace in JSON output"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
        output: Optional[Path] = typer.Option(None, "--output", "-o", help="Write to file"),
    ):
        """Ask My Life: Antahkarana-powered briefing for any moment.

        Compiles who, last time, pending, and suggested questions from your
        notes/docs—grounded and cited. Enriches with local Apple Mail/Calendar
        data. Processes everything through the Antahkarana cognitive stack for
        memory recall, goal alignment, and reasoning.

        Shows confidence on every question and explicitly says
        "I couldn't find X—ask this question" when something is missing.

        Examples::

            sb brief "I have a call with Alice in 10 minutes"
            sb brief "Board presentation on Q3 results" --questions 5
            sb brief "Interview with Bob" --no-llm  # retrieval only, fast
            sb brief "Call with Alice" --show-layers  # show cognitive detail
            sb brief "Call with Alice" --json --trace  # full cognitive JSON
            sb brief "Quick sync" --no-apple  # vault-only, no mail/cal
        """
        settings = get_settings()
        if top_k is None:
            top_k = getattr(settings.retrieval, "top_k", 12) or 12
        top_k = min(max(top_k, 5), 50)

        event_log = get_event_log()
        retriever = get_retriever()

        pack_service = ContextPackService(
            db_path=settings.paths.db_path,
            state_dir=settings.paths.state_dir,
            vault_path=settings.paths.vault,
            retriever=retriever,
            event_log=event_log,
        )

        # ── LLM provider ──────────────────────────────────────────────
        provider = None
        if not no_llm:
            try:
                provider = _get_provider(settings)
            except Exception:
                console.print(
                    "[yellow]No LLM provider available; using retrieval-only mode.[/yellow]"
                )
                no_llm = True

        # ── Apple enrichment ───────────────────────────────────────────
        # Force native-only provider for briefings:
        # 1. MCP stdio subprocess is too slow (5s timeout) for interactive use
        # 2. Pass FallbackAppleProvider as mcp_provider so _candidate_providers
        #    skips MCP entirely (its health returns "unavailable")
        # 3. Native osascript gets 30s timeout — mail search can be slow on
        #    large mailboxes
        apple_service = None
        if not no_apple:
            try:
                from brain.apple.providers.fallback import FallbackAppleProvider
                from brain.apple.providers.native import NativeAppleDataProvider
                from brain.apple.service import AppleIntegrationService

                native = NativeAppleDataProvider(
                    preferred_mail_accounts=list(settings.apple.preferred_mail_account_names),
                    preferred_calendar_names=list(settings.apple.preferred_calendar_names),
                    body_preview_limit=settings.apple.body_preview_limit,
                    script_timeout_s=30,
                )
                apple_service = AppleIntegrationService(
                    settings=settings,
                    event_log=event_log,
                    native_provider=native,
                    mcp_provider=FallbackAppleProvider("MCP disabled for briefings"),
                )
                health = apple_service.health()
                if health.state == "unavailable":
                    console.print("[dim]Apple integration: unavailable[/dim]")
                    apple_service = None
                else:
                    console.print(
                        f"[dim]Apple integration: {health.state} (provider={health.provider})[/dim]"
                    )
            except Exception:
                pass  # non-fatal; bridge handles None gracefully

        # ── Person extraction ──────────────────────────────────────────
        person_name = _extract_person_name(moment_prompt)

        # ── Build briefing via Antahkarana bridge ──────────────────────
        db_path = settings.paths.antahkarana_db_path
        bridge = AntahkaranaBriefingBridge(db_path)

        with console.status("[bold green]Building Antahkarana-powered briefing…"):
            brief_pack = bridge.build(
                moment_prompt,
                pack_service=pack_service,
                event_log=event_log,
                provider=provider,
                apple_service=apple_service,
                top_k=top_k,
                num_questions=questions,
                include_llm=not no_llm,
                person_name=person_name,
            )

        # ── Output ────────────────────────────────────────────────────
        if json_out:
            out_text = brief_pack.model_dump_json(indent=2)
        else:
            out_text = _render_one_screen(brief_pack, show_layers=show_layers)

        if output:
            output.write_text(out_text, encoding="utf-8")
            console.print(f"[green]Brief written to:[/green] {output}")
        else:
            if json_out:
                from rich.json import JSON

                console.print(JSON(out_text))
            else:
                console.print(
                    Panel(
                        out_text,
                        title="[bold]Ask My Life[/bold] — Antahkarana-powered brief",
                        border_style="blue",
                    )
                )
                console.print(
                    "[dim]Next: sb chat for follow-up · "
                    'sb pack "<intent>" for full context pack[/dim]'
                )

        event_log.log_action(
            action_type="brief",
            description=f"Brief for: {moment_prompt[:80]}",
            input_data={
                "moment_prompt": moment_prompt,
                "top_k": top_k,
                "questions": questions,
                "person_name": person_name,
                "apple_enabled": apple_service is not None,
                "trace_id": brief_pack.cognitive.trace_id,
            },
            output_data={
                "questions_count": len(brief_pack.suggested_questions),
                "gaps_count": len(brief_pack.gaps),
                "citations_count": len(brief_pack.citations),
                "live_sources_active": [
                    src.name
                    for src in brief_pack.live_sources
                    if src.available and src.items_fetched > 0
                ],
                "cognitive_confidence": brief_pack.cognitive.confidence,
            },
        )
