"""sb today: What matters today — Antahkarana-powered daily briefing.

Gathers from all cognitive layers:
  Karma   — pending actions, recent lessons, regrets
  Sankalpa — active goals with progress
  Chitta   — high-importance memories, unresolved tensions
  Ahamkara — current identity themes and values
  Chitta evals — memory health (staleness, contradiction rate)

Synthesizes via LLM into a one-screen "what matters today" brief.
Falls back to structured deterministic output if no LLM is available.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import typer
from rich.panel import Panel

from brain.brief import (
    render_today_extras,
    surface_connections,
    surface_open_question,
    surface_pattern,
)
from brain.cli._factory import (
    console,
    get_event_log,
    get_settings,
)
from brain.cli._operator_context import gather_operator_context_snapshot
from brain.cli._operator_recommendations import suggest_next_steps
from brain.cli.ops_cmd import build_ops_snapshot_payload
from brain.config import get_vault_dir
from brain.eval import generate_with_prompt
from brain.prompts import PromptStore


def _get_db_path() -> str:
    return str(get_settings().paths.antahkarana_db_path)


def _build_stack():
    from brain.antahkarana.builder import build_stack

    return build_stack(_get_db_path())


def _project_briefing_rows(limit: int = 5) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from brain.cli._operator_context import project_briefing_rows

    return project_briefing_rows(settings=get_settings(), limit=limit)


def _recent_meeting_rows(limit: int = 5) -> list[dict[str, Any]]:
    from brain.cli._operator_context import recent_meeting_rows

    return recent_meeting_rows(limit=limit)


def _suggest_next_steps(ctx: dict[str, Any], *, limit: int = 3) -> list[str]:
    return suggest_next_steps(ctx, limit=limit)


def _operator_snapshot_context(ctx: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "gmail_unread",
        "upcoming_events",
        "project_summaries",
        "commitments",
        "scheduled_tasks",
        "recent_meetings",
        "pending_governed_actions",
        "pending_draft_sends",
        "pending_commitment_reminders",
        "recent_denied_actions",
        "stale_commitments",
        "dormant_projects",
        "decision_watchlist",
    )
    return {key: ctx[key] for key in keys if key in ctx}


# ---------------------------------------------------------------------------
# Gather context from each layer
# ---------------------------------------------------------------------------


def _gather(stack, *, provider=None) -> dict:
    """Pull today-relevant data from every Antahkarana layer plus daily log.

    When ``provider`` is supplied, the brief-extras surfaces (pattern,
    open question) may use the LLM for richer rephrasing. Otherwise the
    deterministic fallbacks run.
    """
    from brain.antahkarana.chitta.evals import ChittaEvalHarness
    from brain.antahkarana.contracts import LayerID

    ctx: dict = {"gathered_at": datetime.now(timezone.utc).isoformat()}

    # ── Daily log — heartbeat briefing + habits ──
    try:
        from brain.daily.log import DailyLog
        from brain.habits.tracker import HabitsTracker

        vault_root = get_vault_dir()
        log = DailyLog(vault_root)
        log_text = log.read()
        if log_text:
            ctx["daily_log_exists"] = True
            # Extract heartbeat section if present
            import re

            hb_match = re.search(r"## heartbeat \[.*?\]\n\n(.*?)(?=\n## |\Z)", log_text, re.DOTALL)
            if hb_match:
                ctx["heartbeat_briefing"] = hb_match.group(1).strip()[:600]

        tracker = HabitsTracker(vault_root)
        ctx["habits"] = tracker.completion_summary(log_text)
    except Exception:
        pass

    # ── Karma: pending next-actions, lessons, regrets ──
    karma = stack.get_handler(LayerID.KARMA)
    if karma:
        pending = karma.get_pending_actions(limit=10)
        ctx["pending_actions"] = [
            {"id": a.id[:8], "description": a.description, "due": a.due_date, "source": a.source}
            for a in pending
        ]
        lessons = karma.get_lessons()
        ctx["recent_lessons"] = [
            {"action": e.input_summary[:80], "lesson": e.lesson} for e in lessons[:5] if e.lesson
        ]
        regrets = karma.get_regrets(limit=3)
        ctx["open_regrets"] = [
            {"action": e.input_summary[:80], "lesson": e.lesson or "(no lesson recorded)"}
            for e in regrets
        ]
        stats = karma.action_stats()
        ctx["karma_stats"] = stats

    # ── Sankalpa: active goals ──
    sankalpa = stack.get_handler(LayerID.SANKALPA)
    if sankalpa:
        goals = sankalpa.active_goals()
        ctx["active_goals"] = [
            {
                "title": g.title,
                "progress": f"{g.progress:.0%}",
                "priority": g.priority,
                "deadline": g.deadline,
            }
            for g in goals
        ]

    # ── Chitta: important memories + tensions ──
    chitta = stack.get_handler(LayerID.CHITTA)
    if chitta:
        # Recent high-importance memories
        all_stats = chitta.stats()
        ctx["memory_stats"] = all_stats

        # Memory health via eval harness
        harness = ChittaEvalHarness(chitta)
        staleness = harness.eval_staleness()
        contradictions = harness.eval_contradictions()
        ctx["memory_health"] = {
            "total": staleness.total_memories,
            "stale_rate": f"{staleness.stale_rate:.1%}",
            "avg_strength": round(staleness.avg_live_strength, 3),
            "unresolved_tensions": contradictions.unresolved_tensions,
            "contradiction_rate": f"{contradictions.contradiction_rate:.3f}",
        }

    # ── Ahamkara: identity snapshot ──
    ahamkara = stack.get_handler(LayerID.AHAMKARA)
    if ahamkara:
        model = ahamkara.self_model
        ctx["identity"] = {
            "name": model.name or "(not set)",
            "roles": [r.name for r in model.roles if r.active],
            "themes": model.current_themes,
            "values": model.values,
            "projects": list(model.project_ownership.keys()),
        }

    # ── Linear: in-progress issues ──
    try:
        import os

        from brain.connectors.linear import LinearConnector

        settings = get_settings()
        api_key = os.environ.get(settings.connectors.linear.api_key_env, "")
        if api_key:
            connector = LinearConnector(api_key=api_key)
            issues = connector.list_issues(states=["In Progress"], assignee_me=True, limit=10)
            ctx["linear_issues"] = [
                {"id": i.identifier, "title": i.title[:60], "state": i.state} for i in issues
            ]
    except Exception:
        pass

    # ── Asana: my tasks due today or overdue ──
    try:
        import os

        from brain.connectors.asana import AsanaConnector

        settings = get_settings()
        pat = os.environ.get(settings.connectors.asana.pat_env, "")
        if pat:
            connector = AsanaConnector(pat=pat)
            tasks = connector.list_my_tasks(limit=10)
            ctx["asana_tasks"] = [
                {"name": t.name[:60], "due": t.due_on, "project": t.project_name[:30]}
                for t in tasks
            ]
    except Exception:
        pass

    ctx.update(
        gather_operator_context_snapshot(
            settings=get_settings(),
            project_limit=5,
            task_limit=10,
            meeting_limit=5,
            upcoming_days=1,
            upcoming_limit=5,
            project_rows_fn=_project_briefing_rows,
            recent_meeting_rows_fn=_recent_meeting_rows,
        )
    )
    ctx["work_graph"] = (
        build_ops_snapshot_payload(operator_context=_operator_snapshot_context(ctx)).get(
            "work_graph"
        )
        or {}
    )

    # ── Brief extras: surprising connections / cross-capture pattern / open question ──
    try:
        vault_dir = get_vault_dir()
        wiki_dir = vault_dir / "wiki"
        ctx["connections"] = [
            c.model_dump() for c in surface_connections(wiki_dir=wiki_dir, window_days=7, k=3)
        ]
    except Exception:
        ctx["connections"] = []

    if chitta is not None:
        try:
            ctx["pattern"] = surface_pattern(
                chitta_store=chitta, window_days=7, provider=provider
            ).model_dump()
        except Exception:
            ctx["pattern"] = {"insights": [], "cluster_sizes": [], "sample_topics": []}
    else:
        ctx["pattern"] = {"insights": [], "cluster_sizes": [], "sample_topics": []}

    try:
        ctx["open_question"] = surface_open_question(
            vault_dir=get_vault_dir(),
            decision_watchlist=ctx.get("decision_watchlist") or [],
            provider=provider,
        ).model_dump()
    except Exception:
        ctx["open_question"] = {"question": "", "source": "", "detail": ""}

    return ctx


# ---------------------------------------------------------------------------
# Render (deterministic fallback)
# ---------------------------------------------------------------------------


def _render_deterministic(ctx: dict) -> str:
    """Render a structured brief without LLM."""
    lines: list[str] = []

    # Identity
    identity = ctx.get("identity", {})
    if identity.get("name") and identity["name"] != "(not set)":
        lines.append(f"Good morning, {identity['name']}.")
    lines.append("")

    # Pending actions
    actions = ctx.get("pending_actions", [])
    if actions:
        lines.append(f"PENDING ACTIONS ({len(actions)})")
        for a in actions:
            due = f"  due:{a['due']}" if a.get("due") else ""
            lines.append(f"  {a['id']}  {a['description'][:70]}{due}")
        lines.append("")
    else:
        lines.append("No pending actions — all loops closed.")
        lines.append("")

    commitments = ctx.get("commitments", [])
    if commitments:
        lines.append(f"COMMITMENTS ({len(commitments)})")
        for commitment in commitments[:5]:
            due = f"  due:{commitment['due_date']}" if commitment.get("due_date") else ""
            owner = f"  owner:{commitment['owner']}" if commitment.get("owner") else ""
            lines.append(f"  {commitment['title'][:70]}{owner}{due}")
        lines.append("")

    stale_commitments = ctx.get("stale_commitments", [])
    if stale_commitments:
        lines.append(f"STALE COMMITMENTS ({len(stale_commitments)})")
        for commitment in stale_commitments[:5]:
            owner = f"  owner:{commitment['owner']}" if commitment.get("owner") else ""
            lines.append(
                f"  {commitment['title'][:70]}{owner}  due:{commitment.get('due_date') or '-'}  overdue:{commitment.get('days_overdue')}d"  # noqa: E501
            )
        lines.append("")

    decision_watchlist = ctx.get("decision_watchlist", [])
    if decision_watchlist:
        lines.append(f"DECISION WATCHLIST ({len(decision_watchlist)})")
        for row in decision_watchlist[:5]:
            project = f"  project:{row['project']}" if row.get("project") else ""
            lines.append(
                f"  {row['title'][:70]}  assessment:{row.get('assessment')}{project}  "
                f"stale:{row.get('stale_commitment_count', 0)}  "
                f"pending:{row.get('pending_action_count', 0)}  "
                f"denied:{row.get('denied_action_count', 0)}"
            )
        lines.append("")

    pending_actions = ctx.get("pending_governed_actions", [])
    if pending_actions:
        lines.append(f"PENDING APPROVALS ({len(pending_actions)})")
        for action in pending_actions[:5]:
            target = f"  target:{action['target']}" if action.get("target") else ""
            commitment = (
                f"  commitment:{action['commitment_id']}" if action.get("commitment_id") else ""
            )
            lines.append(f"  {action['action_type']}  {action['title'][:70]}{target}{commitment}")
        lines.append("")

    work_graph = ctx.get("work_graph", {})
    top_items = work_graph.get("top_items", [])
    if top_items:
        summary = work_graph.get("summary") or {}
        lines.append("WORK GRAPH PRIORITIES")
        lines.append(
            "  "
            f"projects:{summary.get('active_project_count', 0)}  "
            f"commitments:{summary.get('open_commitment_count', 0)}  "
            f"tasks:{summary.get('open_task_count', 0)}  "
            f"approvals:{summary.get('pending_approval_count', 0)}  "
            f"conversations:{summary.get('conversation_count', 0)}  "
            f"conversation_followthrough:{summary.get('conversation_followthrough_count', 0)}  "
            f"meeting_followthrough:{summary.get('meeting_followthrough_count', 0)}  "
            f"conversation_commitments:{summary.get('conversation_commitment_count', 0)}  "
            f"drafts:{summary.get('active_draft_count', 0)}  "
            f"inbox_threads:{summary.get('inbox_thread_count', 0)}  "
            f"open_loops:{summary.get('open_loop_count', 0)}  "
            f"waiting_on:{summary.get('waiting_on_count', 0)}"
        )
        for item in top_items[:5]:
            lines.append(
                f"  {item.get('entity_type')}  {str(item.get('title') or '')[:70]}  "
                f"score:{item.get('score')}  why:{item.get('why')}"
            )
        lines.append("")
    people_focus = work_graph.get("people_focus", [])
    if people_focus:
        lines.append(f"PEOPLE FOCUS ({len(people_focus)})")
        for row in people_focus[:3]:
            lines.append(
                f"  {row.get('display_name') or row.get('person_id')}  "
                f"score:{row.get('score')}  why:{row.get('reason_summary')}"
            )
        lines.append("")

    inbox_threads = work_graph.get("inbox_threads", [])
    if inbox_threads:
        lines.append(f"INBOX REPLY LOOPS ({len(inbox_threads)})")
        for row in inbox_threads[:3]:
            lines.append(
                f"  {str(row.get('subject') or row.get('thread_id') or row.get('id') or '')[:70]}  "
                f"from:{row.get('from') or row.get('reply_to') or '-'}  "
                f"state:{row.get('waiting_state') or '-'}"
            )
        lines.append("")

    active_drafts = work_graph.get("active_drafts", [])
    if active_drafts:
        lines.append(f"ACTIVE DRAFTS ({len(active_drafts)})")
        for row in active_drafts[:3]:
            lines.append(
                f"  {str(row.get('subject') or row.get('draft_id') or '')[:70]}  "
                f"to:{row.get('to') or '-'}  "
                f"type:{row.get('source_type') or 'draft'}"
            )
        lines.append("")

    active_conversations = work_graph.get("active_conversations", [])
    if active_conversations:
        lines.append(f"ACTIVE CONVERSATIONS ({len(active_conversations)})")
        for row in active_conversations[:3]:
            lines.append(
                f"  {str(row.get('title') or row.get('conversation_id') or '')[:70]}  "
                f"with:{row.get('participant_display_name') or '-'}  "
                f"state:{row.get('waiting_state') or '-'}"
            )
            for item in list(row.get("derived_commitments") or [])[:2]:
                lines.append(
                    f"    commitment:{item.get('title')}"
                    + (f" due:{item.get('due_hint')}" if item.get("due_hint") else "")
                    + (
                        f" promoted:{item.get('promoted_commitment_id')}"
                        if item.get("promoted_commitment_id")
                        else ""
                    )
                )
        lines.append("")

    denied_actions = ctx.get("recent_denied_actions", [])
    if denied_actions:
        lines.append(f"RECENT DENIALS ({len(denied_actions)})")
        for action in denied_actions[:5]:
            commitment = (
                f"  commitment:{action['commitment_id']}" if action.get("commitment_id") else ""
            )
            lines.append(f"  {action['action_type']}  {action['title'][:70]}{commitment}")
        lines.append("")

    # Active goals
    goals = ctx.get("active_goals", [])
    if goals:
        lines.append(f"ACTIVE GOALS ({len(goals)})")
        for g in goals:
            bar = "#" * int(float(g["progress"].rstrip("%")) / 10) + "." * (
                10 - int(float(g["progress"].rstrip("%")) / 10)
            )
            dl = f"  deadline:{g['deadline']}" if g.get("deadline") else ""
            lines.append(f"  [{bar}] {g['progress']:>4s}  p={g['priority']:.1f}  {g['title']}{dl}")
        lines.append("")

    # Lessons learned
    lessons = ctx.get("recent_lessons", [])
    if lessons:
        lines.append(f"RECENT LESSONS ({len(lessons)})")
        for ls in lessons:
            lines.append(f"  {ls['lesson'][:80]}")
        lines.append("")

    # Open regrets
    regrets = ctx.get("open_regrets", [])
    if regrets:
        lines.append(f"OPEN REGRETS ({len(regrets)})")
        for r in regrets:
            lines.append(f"  {r['action'][:40]} — {r['lesson'][:40]}")
        lines.append("")

    # Memory health
    mh = ctx.get("memory_health", {})
    if mh:
        lines.append("MEMORY HEALTH")
        lines.append(
            f"  {mh['total']} memories  |  stale: {mh['stale_rate']}  |  "
            f"avg strength: {mh['avg_strength']}  |  tensions: {mh['unresolved_tensions']}"
        )
        lines.append("")

    # Themes
    themes = identity.get("themes", [])
    if themes:
        lines.append(f"CURRENT THEMES: {', '.join(themes)}")

    # Habits
    habits = ctx.get("habits", {})
    if habits and habits.get("total", 0) > 0:
        lines.append("")
        lines.append(f"HABITS: {habits['completed']}/{habits['total']} complete today")
        for h in habits.get("habits", []):
            check = "✓" if h["done"] else "○"
            lines.append(f"  {check} {h['name']} [{h['pillar']}]")

    # Linear in-progress
    linear = ctx.get("linear_issues", [])
    if linear:
        lines.append("")
        lines.append(f"LINEAR IN PROGRESS ({len(linear)})")
        for issue in linear:
            lines.append(f"  [{issue['id']}] {issue['title']}")

    # Asana tasks
    asana = ctx.get("asana_tasks", [])
    if asana:
        lines.append("")
        lines.append(f"ASANA TASKS ({len(asana)})")
        for t in asana:
            due = f"  due:{t['due']}" if t.get("due") else ""
            lines.append(f"  ○ {t['name']}{due}")

    projects = ctx.get("project_summaries", [])
    if projects:
        lines.append("")
        lines.append(f"ACTIVE PROJECTS ({len(projects)})")
        for project in projects:
            latest = (
                f"  latest:{project['latest_meeting_title']} ({project['latest_meeting_date']})"
                if project.get("latest_meeting_title")
                else ""
            )
            deadline = f"  deadline:{project['deadline']}" if project.get("deadline") else ""
            commitment_count = project.get(
                "open_commitment_count", project.get("open_task_count", 0)
            )
            lines.append(
                f"  {project['name']}  commitments:{commitment_count}  decisions:{project.get('decision_count', 0)}{deadline}{latest}"  # noqa: E501
            )

    dormant_projects = ctx.get("dormant_projects", [])
    if dormant_projects:
        lines.append("")
        lines.append(f"DORMANT PROJECTS ({len(dormant_projects)})")
        for project in dormant_projects[:5]:
            lag = (
                f"last_meeting:{project['days_since_latest_meeting']}d"
                if project.get("days_since_latest_meeting") is not None
                else "last_meeting:none"
            )
            lines.append(
                f"  {project['name']}  commitments:{project.get('open_commitment_count', 0)}  {lag}"
            )

    recent_meetings = ctx.get("recent_meetings", [])
    if recent_meetings:
        lines.append("")
        lines.append(f"RECENT MEETING CLOSURES ({len(recent_meetings)})")
        for meeting in recent_meetings[:4]:
            project = f"  project:{meeting['project']}" if meeting.get("project") else ""
            lines.append(
                f"  {meeting['meeting_title']} ({meeting.get('meeting_date') or 'unknown'})  "
                f"decisions:{meeting['decision_count']}  actions:{meeting['action_count']}  questions:{meeting['question_count']}{project}"  # noqa: E501
            )

    upcoming_events = ctx.get("upcoming_events", [])
    if upcoming_events:
        lines.append("")
        lines.append(f"UPCOMING MEETINGS ({len(upcoming_events)})")
        for event in upcoming_events[:3]:
            location = f"  location:{event['location']}" if event.get("location") else ""
            attendees = (
                f"  attendees:{event['attendee_count']}" if event.get("attendee_count") else ""
            )
            lines.append(f"  {event['start']}  {event['summary']}{location}{attendees}")

    if "gmail_unread" in ctx:
        lines.append("")
        lines.append(f"GMAIL UNREAD: {ctx['gmail_unread']}")

    # Heartbeat briefing (if available)
    if hb := ctx.get("heartbeat_briefing"):
        lines.append("")
        lines.append("TODAY'S BRIEFING (from heartbeat)")
        lines.append(hb[:400])

    extras = render_today_extras(ctx)
    if extras:
        lines.append(extras)

    suggestions = suggest_next_steps(ctx)
    if suggestions:
        lines.append("")
        lines.append("SUGGESTED NEXT STEPS")
        for step in suggestions:
            lines.append(f"  {step}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# LLM synthesis
# ---------------------------------------------------------------------------

_PROMPT_STORE = PromptStore(allow_overrides=False)


def _synthesize(ctx: dict, provider, *, event_log) -> str:
    """Use LLM to synthesize gathered context into a daily brief."""
    context_json = json.dumps(ctx, indent=2, default=str)
    runtime = generate_with_prompt(
        provider,
        prompt_store=_PROMPT_STORE,
        prompt_id="today.brief",
        variables={"context_json": context_json},
        tools=[],
        request_text="What matters today?",
        context_text=context_json,
        callsite="cli.today",
        session_id="today",
        trace_id="today",
        event_log=event_log,
    )
    return runtime.result.text


# ---------------------------------------------------------------------------
# Vault sink
# ---------------------------------------------------------------------------


def _write_today_brief(brief_text: str, ctx: dict | None = None) -> str:
    """Write the rendered brief to vault/00_inbox/briefs/YYYY-MM-DD-daily.md.

    Emits Obsidian-friendly markdown:
      * YAML frontmatter (queryable via Obsidian Properties view).
      * No code-fence wrapper — body renders as proper markdown.
      * Tag ``sb/brief/daily`` so the brief is filterable from Obsidian's tag pane.
    """
    from datetime import date, datetime, timezone
    from pathlib import Path

    ctx = ctx or {}
    today_iso = date.today().isoformat()
    now_iso = datetime.now(timezone.utc).isoformat()

    pending = len(ctx.get("pending_actions") or [])
    connections = len(ctx.get("connections") or [])
    pattern_clusters = len((ctx.get("pattern") or {}).get("insights") or [])
    open_q = (ctx.get("open_question") or {}).get("question", "")

    frontmatter = "\n".join(
        [
            "---",
            f"date: {today_iso}",
            "type: brief",
            "brief_type: daily",
            f"created_at: {now_iso}",
            f"pending_actions: {pending}",
            f"connections: {connections}",
            f"pattern_clusters: {pattern_clusters}",
            "tags: [sb/brief/daily]",
            "---",
            "",
        ]
    )

    body_parts = [f"# Daily brief — {today_iso}", ""]
    if open_q:
        body_parts.append(f"> **Open question:** {open_q}")
        body_parts.append("")
    body_parts.append(brief_text)

    vault = get_vault_dir()
    target_dir = Path(vault) / "00_inbox" / "briefs"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{today_iso}-daily.md"
    target.write_text(frontmatter + "\n".join(body_parts) + "\n", encoding="utf-8")
    return str(target)


# ---------------------------------------------------------------------------
# CLI command
# ---------------------------------------------------------------------------


def register(app: typer.Typer) -> None:
    @app.command("today")
    def today(
        no_llm: bool = typer.Option(
            False, "--no-llm", help="Skip LLM synthesis; deterministic only"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output raw gathered context as JSON"),
        write_vault: bool = typer.Option(
            False,
            "--write-vault",
            help="Persist the rendered brief to vault/00_inbox/briefs/YYYY-MM-DD-daily.md",
        ),
    ) -> None:
        """What matters today — daily operator briefing from Antahkarana and local work state.

        Pulls pending actions, commitments, active projects, recent meeting closures,
        recent lessons, memory health, and identity themes, then synthesizes priorities.
        Adds three brief-extras sections: surprising connections, cross-capture pattern,
        and one open question.

        Examples::

            sb today                       # full LLM-synthesized brief
            sb today --no-llm              # deterministic structured output
            sb today --json                # raw JSON for piping
            sb today --write-vault         # persist to vault/00_inbox/briefs/
        """
        settings = get_settings()
        event_log = get_event_log()

        provider = None
        if not no_llm:
            try:
                from brain.cli._helpers import _get_provider

                provider = _get_provider(settings)
            except Exception:
                provider = None

        with console.status("[bold green]Gathering from Antahkarana layers..."):
            stack = _build_stack()
            ctx = _gather(stack, provider=provider)

        if json_out:
            payload = dict(ctx)
            payload["operator_snapshot"] = build_ops_snapshot_payload(
                operator_context=_operator_snapshot_context(ctx)
            )
            if write_vault:
                payload["brief_path"] = _write_today_brief(_render_deterministic(ctx), ctx=ctx)
            typer.echo(json.dumps(payload, indent=2, default=str))
            return

        # LLM synthesis
        brief_text = None
        if not no_llm and provider is not None:
            try:
                with console.status("[bold green]Synthesizing daily brief..."):
                    brief_text = _synthesize(ctx, provider, event_log=event_log)
            except Exception:
                console.print(
                    "[yellow]No LLM available — falling back to structured output.[/yellow]"
                )
        elif not no_llm and provider is None:
            console.print("[yellow]No LLM available — falling back to structured output.[/yellow]")

        if brief_text is None:
            brief_text = _render_deterministic(ctx)

        console.print(
            Panel(
                brief_text,
                title="[bold]What Matters Today[/bold]",
                border_style="green",
            )
        )

        if write_vault:
            path = _write_today_brief(brief_text, ctx=ctx)
            console.print(f"[dim]Brief saved to {path}[/dim]")

        suggestions = suggest_next_steps(ctx)
        if suggestions:
            console.print(f"[dim]Suggested next commands: {' · '.join(suggestions)}[/dim]")
        else:
            console.print(
                "[dim]Next: sb decide '<question>' for decisions · sb reflect for end-of-day[/dim]"
            )

        event_log.log_action(
            action_type="today_brief",
            description="Daily cognitive briefing",
            input_data={"no_llm": no_llm, "write_vault": write_vault},
            output_data={
                "pending_actions": len(ctx.get("pending_actions", [])),
                "commitments": len(ctx.get("commitments", [])),
                "scheduled_tasks": len(ctx.get("scheduled_tasks", [])),
                "gmail_unread": int(ctx.get("gmail_unread") or 0),
                "upcoming_events": len(ctx.get("upcoming_events", [])),
                "active_goals": len(ctx.get("active_goals", [])),
                "active_projects": len(ctx.get("project_summaries", [])),
                "recent_meetings": len(ctx.get("recent_meetings", [])),
                "lessons": len(ctx.get("recent_lessons", [])),
                "regrets": len(ctx.get("open_regrets", [])),
                "connections": len(ctx.get("connections", [])),
                "pattern_clusters": len((ctx.get("pattern") or {}).get("insights") or []),
                "open_question_source": (ctx.get("open_question") or {}).get("source", ""),
            },
        )
