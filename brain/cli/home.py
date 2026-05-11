"""Guided home screen for the ``sb`` CLI."""

from __future__ import annotations

import os
import subprocess
import sys

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from brain.cli._factory import console
from brain.cli.ops_cmd import build_ops_snapshot_payload
from brain.interactive_prompt import prompt_text


def _operator_actions_table(*, first_run: bool) -> Table:
    table = Table(title="Operator Loops")
    table.add_column("Loop", style="cyan")
    table.add_column("Command", style="green")

    if first_run:
        table.add_row("Guided setup", "sb onboard")
        table.add_row("Environment check", "sb doctor")
        table.add_row("Capture context", 'sb capture note "Remember this"')
        table.add_row("Daily brief", "sb today")
        table.add_row("Inbox brief", "sb inbox brief")
        table.add_row("Meeting prep", "sb meeting prep")
    else:
        table.add_row("Daily brief", "sb today")
        table.add_row("Capture context", 'sb capture note "Remember this"')
        table.add_row("Inbox brief", "sb inbox brief")
        table.add_row("Meeting prep", "sb meeting prep")
        table.add_row("Project continuity", "sb projects brief <project_id>")
        table.add_row("Proactive review", "sb proactivity review")
        table.add_row("Pending approvals", "sb actions list --status pending_approval")
        table.add_row("Resume chat", "sb chat --resume")

    return table


def _operator_recommendations(
    payload: dict[str, object], *, limit: int = 3
) -> list[tuple[str, str]]:
    rows = payload.get("recommended_actions") or []
    return [
        (str(row.get("why") or ""), str(row.get("command") or ""))
        for row in rows[:limit]
        if row.get("command")
    ]


def _recommendations_table(payload: dict[str, object]) -> Table:
    table = Table(title="Recommended Now")
    table.add_column("Why", style="cyan")
    table.add_column("Command", style="green")
    for reason, command in _operator_recommendations(payload):
        table.add_row(reason, command)
    return table


def _work_graph_focus_table(payload: dict[str, object]) -> Table | None:
    work_graph = payload.get("work_graph") or {}
    rows = work_graph.get("top_items") or []
    if not rows:
        return None

    table = Table(title="Work Graph Focus")
    table.add_column("Type", style="cyan")
    table.add_column("Title", style="white")
    table.add_column("Why", style="dim")
    table.add_column("Score", style="green")
    for row in rows[:5]:
        table.add_row(
            str(row.get("entity_type") or ""),
            str(row.get("title") or "")[:72],
            str(row.get("why") or "")[:84],
            str(row.get("score") or ""),
        )
    return table


def _inbox_threads_table(payload: dict[str, object]) -> Table | None:
    work_graph = payload.get("work_graph") or {}
    rows = work_graph.get("inbox_threads") or []
    if not rows:
        return None

    table = Table(title="Inbox Reply Loops")
    table.add_column("Subject", style="white")
    table.add_column("From", style="cyan")
    table.add_column("State", style="dim")
    for row in rows[:5]:
        table.add_row(
            str(row.get("subject") or "")[:72],
            str(row.get("from") or row.get("reply_to") or "")[:32],
            str(row.get("waiting_state") or ""),
        )
    return table


def _people_focus_table(payload: dict[str, object]) -> Table | None:
    work_graph = payload.get("work_graph") or {}
    rows = work_graph.get("people_focus") or []
    if not rows:
        return None

    table = Table(title="People Focus")
    table.add_column("Person", style="white")
    table.add_column("Why", style="dim")
    table.add_column("Score", style="green")
    for row in rows[:5]:
        table.add_row(
            str(row.get("display_name") or row.get("person_id") or "")[:32],
            str(row.get("reason_summary") or "")[:84],
            str(row.get("score") or ""),
        )
    return table


def _pending_approvals_table(payload: dict[str, object]) -> Table | None:
    context = payload.get("operator_context") or {}
    rows = context.get("pending_governed_actions") or []
    if not rows:
        return None

    table = Table(title="Pending Approvals")
    table.add_column("Type", style="cyan")
    table.add_column("Title", style="white")
    table.add_column("Target", style="green")
    table.add_column("Commitment", style="dim")
    for row in rows[:5]:
        table.add_row(
            str(row.get("action_type") or ""),
            str(row.get("title") or "")[:72],
            str(row.get("target") or ""),
            str(row.get("commitment_id") or ""),
        )
    return table


def _recent_denials_table(payload: dict[str, object]) -> Table | None:
    context = payload.get("operator_context") or {}
    rows = context.get("recent_denied_actions") or []
    if not rows:
        return None

    table = Table(title="Recent Denials")
    table.add_column("Type", style="cyan")
    table.add_column("Title", style="white")
    table.add_column("Commitment", style="dim")
    for row in rows[:5]:
        table.add_row(
            str(row.get("action_type") or ""),
            str(row.get("title") or "")[:72],
            str(row.get("commitment_id") or ""),
        )
    return table


def _stale_loops_table(payload: dict[str, object]) -> Table | None:
    context = payload.get("operator_context") or {}
    stale_commitments = context.get("stale_commitments") or []
    dormant_projects = context.get("dormant_projects") or []
    if not stale_commitments and not dormant_projects:
        return None

    table = Table(title="Stale Loops")
    table.add_column("Type", style="cyan")
    table.add_column("Label", style="white")
    table.add_column("Detail", style="dim")
    for row in stale_commitments[:3]:
        table.add_row(
            "commitment",
            str(row.get("title") or "")[:72],
            f"overdue={row.get('days_overdue')}d",
        )
    for row in dormant_projects[:3]:
        lag = (
            f"last_meeting={row.get('days_since_latest_meeting')}d"
            if row.get("days_since_latest_meeting") is not None
            else "no recent meeting"
        )
        table.add_row("project", str(row.get("name") or row.get("project_id") or ""), lag)
    return table


def _decision_watchlist_table(payload: dict[str, object]) -> Table | None:
    context = payload.get("operator_context") or {}
    rows = context.get("decision_watchlist") or []
    if not rows:
        return None

    table = Table(title="Decision Watchlist")
    table.add_column("Decision", style="white")
    table.add_column("Assessment", style="cyan")
    table.add_column("Signals", style="dim")
    for row in rows[:5]:
        signals = (
            f"stale={row.get('stale_commitment_count', 0)} "
            f"pending={row.get('pending_action_count', 0)} "
            f"denied={row.get('denied_action_count', 0)}"
        )
        table.add_row(
            str(row.get("title") or "")[:72],
            str(row.get("assessment") or ""),
            signals,
        )
    return table


def _status_table(readiness: dict[str, object]) -> Table:
    table = Table(title="Current Status")
    table.add_column("Area", style="cyan")
    table.add_column("State", style="white")

    config_state = str(readiness["config_path"]) if readiness.get("config_present") else "Missing"
    table.add_row("Config file", config_state)

    vault_state = (
        f"{readiness['vault_path']} ({readiness['vault_doc_count']} docs)"
        if readiness.get("vault_exists")
        else f"Missing ({readiness['vault_path']})"
    )
    table.add_row("Vault", vault_state)

    provider = readiness.get("default_provider") or {}
    provider_state = str(provider.get("detail") or "Not configured")
    if provider.get("status") != "configured":
        provider_state = f"Not ready ({provider_state})"
    table.add_row("LLM provider", provider_state)

    context_state = (
        f"Ready ({readiness['context_item_count']} items)"
        if readiness.get("context_index_ready")
        else "Not built yet"
    )
    promoted_state = (
        f"Ready ({readiness['promoted_knowledge_count']} promoted records)"
        if readiness.get("promoted_knowledge_ready")
        else "Not built yet"
    )
    table.add_row("Promoted knowledge", promoted_state)
    table.add_row("Offline context index", context_state)

    sessions_state = (
        f"{readiness['recent_session_count']} recent session(s)"
        if readiness.get("recent_session_count")
        else "No recent chats"
    )
    table.add_row("Recent chats", sessions_state)
    return table


def _render_first_run(console_obj: Console, readiness: dict[str, object]) -> None:
    console_obj.print(
        Panel(
            "[bold]First-run checklist[/bold]\n"
            "1. `sb onboard` guided setup + summary\n"
            "2. `sb doctor` inspect your environment\n"
            "3. `sb capture ...` start capturing useful context immediately\n"
            "4. `sb today` and `sb inbox brief` review what matters\n"
            "5. `sb meeting prep` before calls, `sb meeting close` after them",
            title="sb home",
            border_style="green",
        )
    )
    console_obj.print(_status_table(readiness))
    console_obj.print(_operator_actions_table(first_run=True))


def _render_returning(console_obj: Console, payload: dict[str, object]) -> None:
    readiness = payload["readiness"]
    console_obj.print(
        Panel(
            "[bold]Returning setup[/bold]\n"
            "Use `sb home` when you want the shortest path back into the daily operator loop.",
            title="sb home",
            border_style="cyan",
        )
    )
    console_obj.print(_status_table(readiness))
    console_obj.print(_recommendations_table(payload))
    work_graph = _work_graph_focus_table(payload)
    if work_graph is not None:
        console_obj.print(work_graph)
    inbox_threads = _inbox_threads_table(payload)
    if inbox_threads is not None:
        console_obj.print(inbox_threads)
    people_focus = _people_focus_table(payload)
    if people_focus is not None:
        console_obj.print(people_focus)
    approvals = _pending_approvals_table(payload)
    if approvals is not None:
        console_obj.print(approvals)
    denials = _recent_denials_table(payload)
    if denials is not None:
        console_obj.print(denials)
    stale_loops = _stale_loops_table(payload)
    if stale_loops is not None:
        console_obj.print(stale_loops)
    decision_watchlist = _decision_watchlist_table(payload)
    if decision_watchlist is not None:
        console_obj.print(decision_watchlist)
    console_obj.print(_operator_actions_table(first_run=False))
    recent_session_ids = readiness.get("recent_session_ids") or []
    if recent_session_ids:
        console_obj.print(f"[dim]Recent sessions: {', '.join(recent_session_ids)}[/dim]")


def render_home(console_obj: Console | None = None) -> dict[str, object]:
    console_obj = console_obj or console
    payload = build_ops_snapshot_payload()
    readiness = payload["readiness"]
    if readiness.get("first_run"):
        _render_first_run(console_obj, readiness)
    else:
        _render_returning(console_obj, payload)
    return payload


def _run_cli(argv: list[str]) -> int:
    return subprocess.call([sys.executable, "-m", "brain.cli", *argv], env=os.environ.copy())


def _prompt_choice(prompt: str, valid: set[str], *, default: str) -> str:
    def _validate(value: str) -> str | None:
        if value not in valid:
            return f"Choose one of: {', '.join(sorted(valid))}."
        return None

    return prompt_text(
        console=console,
        prompt=prompt,
        default=default,
        required=True,
        validator=_validate,
        history_name="home_actions",
    )


def launch_home(*, interactive: bool) -> None:
    payload = render_home(console)
    readiness = payload["readiness"]
    if not interactive:
        return

    if readiness.get("first_run"):
        console.print(
            "[dim]Choose: 1 onboard, 2 doctor, 3 capture note, 4 today, 5 inbox brief, 6 meeting prep, 0 exit[/dim]"  # noqa: E501
        )
        choice = _prompt_choice("Action", {"0", "1", "2", "3", "4", "5", "6"}, default="1")
        if choice == "0":
            return
        if choice == "1":
            raise typer.Exit(_run_cli(["onboard"]))
        if choice == "2":
            raise typer.Exit(_run_cli(["doctor"]))
        if choice == "3":
            note_text = prompt_text(
                console=console,
                prompt="Quick note",
                default="Remember this",
                required=True,
                history_name="home_capture_note",
            )
            raise typer.Exit(_run_cli(["capture", "note", note_text]))
        if choice == "4":
            raise typer.Exit(_run_cli(["today"]))
        if choice == "5":
            raise typer.Exit(_run_cli(["inbox", "brief"]))
        raise typer.Exit(_run_cli(["meeting", "prep"]))

    console.print(
        "[dim]Choose: 1 today, 2 capture note, 3 inbox brief, 4 meeting prep, 5 projects brief, 6 pending approvals, 7 resume chat, 8 ask, 0 exit[/dim]"  # noqa: E501
    )
    choice = _prompt_choice("Action", {"0", "1", "2", "3", "4", "5", "6", "7", "8"}, default="1")
    if choice == "0":
        return
    if choice == "1":
        raise typer.Exit(_run_cli(["today"]))
    if choice == "2":
        note_text = prompt_text(
            console=console,
            prompt="Quick note",
            default="Remember this",
            required=True,
            history_name="home_capture_note",
        )
        raise typer.Exit(_run_cli(["capture", "note", note_text]))
    if choice == "3":
        raise typer.Exit(_run_cli(["inbox", "brief"]))
    if choice == "4":
        raise typer.Exit(_run_cli(["meeting", "prep"]))
    if choice == "5":
        project_id = prompt_text(
            console=console,
            prompt="Project ID",
            required=True,
            history_name="home_project_id",
        )
        raise typer.Exit(_run_cli(["projects", "brief", project_id]))
    if choice == "6":
        raise typer.Exit(_run_cli(["actions", "list", "--status", "pending_approval"]))
    if choice == "7":
        raise typer.Exit(_run_cli(["chat", "--resume"]))
    question = prompt_text(
        console=console,
        prompt="Question",
        required=True,
        history_name="home_ask_question",
    )
    raise typer.Exit(_run_cli(["ask", question]))


def register(app: typer.Typer) -> None:
    @app.command()
    def home() -> None:
        """Open the guided home screen with common next actions."""
        launch_home(interactive=sys.stdin.isatty())
