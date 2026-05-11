"""CLI commands for the MeetingCopilotAgent.

Usage:
    sb meeting extract <transcript-file>
    sb meeting extract --text "Alice: Will fix by Friday ..."
    sb meeting extract --json < transcript.txt
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

import typer
from rich.table import Table

from brain.cli._factory import (
    console,
    get_a2a_bus,
    get_decision_catalog,
    get_event_log,
    get_runtime_decision_store,
)
from brain.cli._input import InputResolutionError, resolve_input
from brain.config import get_settings
from brain.decisions.meeting_workflow import (
    MeetingWorkflowRequest,
    is_valid_meeting_date,
    run_meeting_workflow,
)


def _select_meeting_event(events: list[Any], selector: Optional[str]) -> Any | None:
    if not events:
        return None
    if not selector:
        return events[0]

    needle = selector.strip().lower()
    if not needle:
        return events[0]

    for event in events:
        if str(getattr(event, "id", "")).lower() == needle:
            return event

    for event in events:
        haystacks = [
            str(getattr(event, "summary", "")),
            str(getattr(event, "location", "")),
            *[str(item) for item in getattr(event, "attendees", [])],
        ]
        if any(needle in item.lower() for item in haystacks if item):
            return event
    return None


def _canonical_email(value: str) -> str:
    match = re.search(r"<([^>]+)>", value)
    if match:
        return match.group(1).strip().lower()
    return value.strip().lower()


def _meeting_prep_project_context(
    *,
    db_path: Path,
    project: Optional[str],
    project_id: Optional[str],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not project and not project_id:
        return None, None

    from brain.projects.store import ProjectStore

    store = ProjectStore(db_path)
    project_row = store.get_project(project_id) if project_id else None
    project_name = project or (project_row.name if project_row else None)

    if project_id and project_row is None:
        return None, {
            "source": "project",
            "status": "not_found",
            "project_id": project_id,
            "project": project or None,
        }

    decision_rows = (
        get_decision_catalog().list(project=project_name, limit=5) if project_name else []
    )
    meeting_rows = [
        row
        for row in get_runtime_decision_store().query(decision_key="myra.meeting.extract", limit=20)
        if (row.get("metadata") or {}).get("project_id") == project_id
        or (project_name and (row.get("metadata") or {}).get("project") == project_name)
    ]
    task_rows = store.list_tasks(project_id=project_id) if project_id else []
    commitment_rows = store.list_commitments(project_id=project_id) if project_id else []
    open_tasks = [row for row in task_rows if row.get("status") in {"pending", "in_progress"}]
    open_commitments = [
        row for row in commitment_rows if row.get("status") in {"open", "in_progress"}
    ]
    latest_meeting = meeting_rows[0] if meeting_rows else None

    payload = {
        "project_id": project_id or (project_row.project_id if project_row else None),
        "project": project_name,
        "status": project_row.status if project_row else None,
        "priority": project_row.priority if project_row else None,
        "open_commitments": [
            {
                "commitment_id": row.get("commitment_id"),
                "task_id": row.get("task_id"),
                "title": row.get("title"),
                "owner": row.get("owner"),
                "priority": row.get("priority"),
                "due_date": row.get("due_date"),
                "status": row.get("status"),
            }
            for row in open_commitments[:5]
        ],
        "open_tasks": [
            {
                "task_id": row.get("task_id"),
                "title": row.get("title"),
                "owner": row.get("owner"),
                "priority": row.get("priority"),
                "due_date": row.get("due_date"),
                "status": row.get("status"),
            }
            for row in open_tasks[:5]
        ],
        "recent_decisions": [
            {
                "decision_id": row.get("decision_id"),
                "title": row.get("title"),
                "source_path": row.get("source_path"),
            }
            for row in decision_rows[:5]
        ],
        "latest_meeting": {
            "meeting_title": (latest_meeting.get("metadata") or {}).get("meeting_title"),
            "meeting_date": (latest_meeting.get("metadata") or {}).get("meeting_date"),
            "decision_count": ((latest_meeting.get("output") or {}).get("selected") or {}).get(
                "decision_count", 0
            ),
            "action_count": ((latest_meeting.get("output") or {}).get("selected") or {}).get(
                "action_count", 0
            ),
        }
        if latest_meeting
        else None,
        "summary": {
            "decision_count": len(decision_rows),
            "meeting_count": len(meeting_rows),
            "open_commitment_count": len(open_commitments),
            "open_task_count": len(open_tasks),
        },
    }
    return payload, {
        "source": "project",
        "status": "ok",
        "project_id": payload["project_id"],
        "project": project_name,
    }


def _build_meeting_prep_payload(
    *,
    settings: Any,
    selector: Optional[str],
    project: Optional[str],
    project_id: Optional[str],
    days: int,
    mail_days: int,
    max_emails: int,
    all_calendars: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "selector": selector,
        "days": days,
        "mail_days": mail_days,
        "summary": {
            "attendee_count": 0,
            "email_count": 0,
            "decision_count": 0,
            "meeting_count": 0,
            "open_task_count": 0,
        },
        "sources": [],
        "selected_event": None,
        "recent_emails": [],
        "project_context": None,
    }

    attendee_emails: list[str] = []

    if settings.connectors.gcal.enabled:
        source: dict[str, Any] = {"source": "gcal", "status": "ok", "count": 0}
        try:
            from brain.connectors.gcal import GCalConnector

            connector = GCalConnector.from_settings(settings.connectors.gcal)
            if all_calendars:
                events = connector.list_all_calendars_events(days_ahead=days)
            else:
                events = connector.list_events(days_ahead=days)
            source["count"] = len(events)
            event = _select_meeting_event(events, selector)
            if event is None:
                source["status"] = "not_found"
            else:
                attendee_emails = [_canonical_email(email) for email in event.attendees if email]
                payload["selected_event"] = {
                    "id": event.id,
                    "summary": event.summary,
                    "start": event.start,
                    "end": event.end,
                    "location": event.location,
                    "attendees": attendee_emails,
                    "attendee_count": len(attendee_emails),
                    "calendar_id": event.calendar_id,
                    "html_link": event.html_link,
                }
                source["selected_event_id"] = event.id
                payload["summary"]["attendee_count"] = len(attendee_emails)
        except Exception as exc:
            source["status"] = "error"
            source["error"] = str(exc)
        payload["sources"].append(source)
    else:
        payload["sources"].append({"source": "gcal", "status": "disabled", "count": 0})

    if settings.connectors.gmail.enabled:
        source = {"source": "gmail", "status": "ok", "count": 0}
        if attendee_emails:
            try:
                from brain.connectors.gmail import GmailConnector

                connector = GmailConnector.from_settings(settings.connectors.gmail)
                seen_ids: set[str] = set()
                details: list[Any] = []
                for attendee in attendee_emails:
                    rows = connector.list_messages(
                        max_results=max_emails,
                        query=f"from:{attendee} newer_than:{mail_days}d",
                    )
                    for row in rows:
                        message_id = str(row.get("id") or "")
                        if not message_id or message_id in seen_ids:
                            continue
                        seen_ids.add(message_id)
                        details.append(connector.get_message(message_id))
                        if len(details) >= max_emails:
                            break
                    if len(details) >= max_emails:
                        break
                payload["recent_emails"] = [
                    {
                        "id": item.id,
                        "thread_id": item.thread_id,
                        "subject": item.subject,
                        "from": item.sender,
                        "date": item.date,
                        "snippet": item.snippet,
                        "labels": item.labels,
                    }
                    for item in details
                ]
                source["count"] = len(payload["recent_emails"])
                payload["summary"]["email_count"] = len(payload["recent_emails"])
            except Exception as exc:
                source["status"] = "error"
                source["error"] = str(exc)
        else:
            source["status"] = "skipped"
            source["reason"] = "no attendees on selected event"
        payload["sources"].append(source)
    else:
        payload["sources"].append({"source": "gmail", "status": "disabled", "count": 0})

    project_payload, project_source = _meeting_prep_project_context(
        db_path=settings.paths.db_path,
        project=project,
        project_id=project_id,
    )
    payload["project_context"] = project_payload
    if project_payload:
        payload["summary"]["decision_count"] = project_payload["summary"]["decision_count"]
        payload["summary"]["meeting_count"] = project_payload["summary"]["meeting_count"]
        payload["summary"]["open_task_count"] = project_payload["summary"]["open_task_count"]
    if project_source:
        payload["sources"].append(project_source)

    return payload


def _render_meeting_prep(payload: dict[str, Any]) -> None:
    event = payload.get("selected_event") or {}
    summary = payload.get("summary") or {}
    sources = payload.get("sources") or []

    console.print("[bold]Meeting Prep[/bold]")
    console.print(
        f"  Meeting: {event.get('summary') or '(not found)'} | Start: {event.get('start') or '-'}"
    )
    if event.get("location"):
        console.print(f"  Location: {event['location']}")
    attendees = event.get("attendees") or []
    if attendees:
        console.print(f"  Attendees: {', '.join(attendees)}")
    console.print(
        f"  Prep context: {summary.get('email_count', 0)} attendee mail item(s), "
        f"{summary.get('open_task_count', 0)} open project action(s), "
        f"{summary.get('decision_count', 0)} recent decision(s)"
    )
    if sources:
        parts = []
        for row in sources:
            if row["status"] == "ok":
                parts.append(f"{row['source']}: ok")
            else:
                parts.append(f"{row['source']}: {row['status']}")
        console.print(f"  Sources: {', '.join(parts)}")

    emails = payload.get("recent_emails") or []
    if emails:
        console.print("\n[bold]Recent Attendee Mail[/bold]")
        for row in emails[:5]:
            console.print(f"  • {row['subject']} — {row['from']} [dim]({row['date']})[/dim]")
            if row.get("snippet"):
                console.print(f"    [dim]{row['snippet'][:140]}[/dim]")
    else:
        console.print("\n[dim]No recent attendee mail found.[/dim]")

    project_context = payload.get("project_context")
    if project_context:
        console.print("\n[bold]Project Continuity[/bold]")
        console.print(
            f"  {project_context.get('project') or project_context.get('project_id')} | "
            f"{project_context['summary'].get('open_commitment_count', 0)} open commitment(s), "
            f"{project_context['summary']['decision_count']} decision(s), "
            f"{project_context['summary']['meeting_count']} meeting record(s)"
        )
        latest_meeting = project_context.get("latest_meeting")
        if latest_meeting:
            console.print(
                f"  Latest closure: {latest_meeting.get('meeting_title') or '(untitled)'} "
                f"on {latest_meeting.get('meeting_date') or 'unknown date'}"
            )
        for row in (
            project_context.get("open_commitments") or project_context.get("open_tasks") or []
        )[:3]:
            console.print(
                f"  • Commitment: {row['title']} [dim]owner={row.get('owner') or '-'} due={row.get('due_date') or '-'}[/dim]"  # noqa: E501
            )
        for row in (project_context.get("recent_decisions") or [])[:3]:
            console.print(f"  • Decision: {row['title']}")

    errors = [row for row in sources if row["status"] in {"error", "not_found"}]
    if errors:
        console.print("\n[bold]Source Issues[/bold]")
        for row in errors:
            detail = row.get("error") or row.get("project_id") or row.get("source")
            console.print(f"  • {row['source']}: {row['status']} ({detail})")


def _meeting_close_payload(result: object) -> dict[str, object]:
    return {
        "meeting_title": result.meeting_title,
        "meeting_date": result.meeting_date,
        "transcript_file": str(result.transcript_file),
        "decision_artifact": str(result.decision_artifact),
        "followups_artifact": str(result.followups_artifact),
        "ping_artifact": str(result.ping_artifact) if result.ping_artifact else None,
        "decisions_count": result.decisions_count,
        "actions_count": result.actions_count,
        "questions_count": result.questions_count,
        "catalog_rows_count": result.catalog_rows_count,
        "task_count": result.task_count,
        "commitment_count": len(result.created_commitments),
        "ping_owner_count": result.ping_owner_count,
        "a2a_ping_count": result.a2a_ping_count,
        "governed_action_count": len(result.governed_actions),
        "runtime_record_id": result.runtime_record_id,
        "created_tasks": result.created_tasks,
        "created_commitments": result.created_commitments,
        "governed_actions": result.governed_actions,
        "step_results": [
            {
                "step_id": step.step_id,
                "label": step.label,
                "status": step.status,
                "detail": step.detail,
            }
            for step in result.step_results
        ],
    }


def _render_meeting_close_result(result: object) -> None:
    console.print(
        f"[green]Closed meeting:[/green] {result.meeting_title} "
        f"({result.decisions_count} decisions, {result.actions_count} commitments, {result.questions_count} open questions)"  # noqa: E501
    )
    console.print(f"[cyan]Decision artifact:[/cyan] {result.decision_artifact}")
    console.print(f"[cyan]Follow-ups artifact:[/cyan] {result.followups_artifact}")
    if result.ping_artifact:
        console.print(f"[cyan]Owner pings artifact:[/cyan] {result.ping_artifact}")
    if result.a2a_ping_count:
        console.print(f"[cyan]A2A pings published:[/cyan] {result.a2a_ping_count}")
    console.print(f"[dim]Runtime record:[/dim] {result.runtime_record_id}")

    if result.created_commitments:
        table = Table(title=f"Commitments ({len(result.created_commitments)})")
        table.add_column("Commitment ID", style="cyan")
        table.add_column("Task ID", style="blue")
        table.add_column("Title", style="white")
        table.add_column("Owner", style="magenta")
        table.add_column("Due", style="green")
        for commitment in result.created_commitments:
            table.add_row(
                commitment["commitment_id"],
                commitment["task_id"],
                commitment["title"][:72],
                commitment["owner"],
                commitment["due_date"],
            )
        console.print(table)

    if result.governed_actions:
        table = Table(title=f"Governed Actions ({len(result.governed_actions)})")
        table.add_column("Action ID", style="cyan")
        table.add_column("Type", style="blue")
        table.add_column("Target", style="magenta")
        table.add_column("Status", style="yellow")
        table.add_column("Approval", style="green")
        for action in result.governed_actions:
            table.add_row(
                action["action_id"],
                action["action_type"],
                action["target"],
                action["status"],
                action["approval_status"],
            )
        console.print(table)


def register(app: typer.Typer) -> None:
    meeting_app = typer.Typer(help="MeetingCopilot — transcript to action items.")
    app.add_typer(meeting_app, name="meeting")

    @meeting_app.command("extract")
    def meeting_extract(
        transcript_file: Optional[Path] = typer.Argument(
            None,
            help="Path to transcript file (stdin used if omitted).",
        ),
        text: Optional[str] = typer.Option(
            None,
            "--text",
            "-t",
            help="Transcript as inline string.",
        ),
        title: str = typer.Option("", "--title", help="Meeting title."),
        participants: Optional[str] = typer.Option(
            None,
            "--participants",
            "-p",
            help="Comma-separated participant names.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
        provider_name: str = typer.Option(
            "",
            "--provider",
            help="LLM provider name (anthropic, openai, …). Empty = chain default.",
        ),
        model: str = typer.Option(
            "",
            "--model",
            help="Model name override for the chosen provider.",
        ),
    ) -> None:
        """Extract action items, risks, and follow-ups from a meeting transcript."""
        from brain.meeting import run_meeting_copilot

        # Resolve transcript text — --text accepts @file / stdin (-) shortcuts
        if text:
            try:
                text = resolve_input(text)
            except InputResolutionError as exc:
                console.print(f"[red]Input error:[/red] {exc}")
                raise typer.Exit(1)
            transcript = text
        elif transcript_file:
            if not transcript_file.exists():
                console.print(f"[red]File not found:[/red] {transcript_file}")
                raise typer.Exit(1)
            transcript = transcript_file.read_text(encoding="utf-8")
        elif not sys.stdin.isatty():
            transcript = sys.stdin.read()
        else:
            console.print("[red]Provide a transcript file, --text, or pipe text via stdin.[/red]")
            raise typer.Exit(1)

        plist = [p.strip() for p in (participants or "").split(",") if p.strip()]

        # Build provider if explicitly requested
        llm_provider = None
        if provider_name:
            from brain.providers import make_provider

            llm_provider = make_provider(provider_name, model or None)

        try:
            output = run_meeting_copilot(
                transcript,
                title=title,
                participants=plist,
                provider=llm_provider,
                strict_llm=bool(provider_name),
            )
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]LLM error ({provider_name or 'auto'}):[/red] {exc}")
            raise typer.Exit(1)

        if json_out:
            typer.echo(json.dumps(output.model_dump(), indent=2, default=str))
            return

        console.print(f"[bold]Meeting:[/bold] {output.meeting_title or '(untitled)'}")
        console.print(f"[bold]Trace:[/bold] {output.trace_id}")
        console.print(f"[bold]Latency:[/bold] {output.latency_ms:.1f} ms\n")

        if output.summary:
            console.print(f"[bold]Summary:[/bold] {output.summary}\n")

        if output.action_items:
            table = Table(title=f"Action Items ({len(output.action_items)})")
            table.add_column("Owner", style="cyan")
            table.add_column("Priority", style="yellow")
            table.add_column("Due", style="green")
            table.add_column("Description", style="white", max_width=70)
            for ai in output.action_items:
                table.add_row(
                    ai.owner or "?",
                    ai.priority.value,
                    ai.due_date,
                    ai.description[:80],
                )
            console.print(table)
        else:
            console.print("[dim]No action items detected.[/dim]")

        if output.risks:
            risk_table = Table(title=f"Risks ({len(output.risks)})")
            risk_table.add_column("Level", style="red")
            risk_table.add_column("Description", style="white", max_width=80)
            for r in output.risks:
                risk_table.add_row(r.level.value, r.description[:100])
            console.print(risk_table)

        if output.follow_ups:
            console.print(f"\n[bold]Follow-ups ({len(output.follow_ups)}):[/bold]")
            for f in output.follow_ups:
                console.print(f"  • {f.topic[:80]}")

    @meeting_app.command("close")
    def meeting_close(
        transcript_file: Path = typer.Argument(..., help="Meeting notes or transcript file"),
        project: Optional[str] = typer.Option(None, "--project", help="Optional project label"),
        project_id: Optional[str] = typer.Option(
            None,
            "--project-id",
            help="Optional project id for created follow-up tasks",
        ),
        meeting_title: Optional[str] = typer.Option(
            None,
            "--meeting-title",
            help="Meeting title shown in generated artifacts",
        ),
        meeting_date: Optional[str] = typer.Option(
            None,
            "--meeting-date",
            help="Meeting date (YYYY-MM-DD). Defaults to current date.",
        ),
        engine: str = typer.Option("auto", "--engine", help="Workflow engine: auto|local|adk"),
        adk_model: str = typer.Option(
            "gemini-2.5-flash",
            "--adk-model",
            help="ADK model when --engine adk (or auto with ADK available).",
        ),
        ping_owners: bool = typer.Option(
            True,
            "--ping-owners/--no-ping-owners",
            help="Generate owner ping draft file grouped by assignee",
        ),
        publish_a2a_pings: bool = typer.Option(
            False,
            "--a2a-pings/--no-a2a-pings",
            help="Also publish owner pings to the local A2A queue",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Close a meeting into persisted decisions, commitments, and follow-ups."""
        if not transcript_file.exists():
            console.print(f"[red]File not found:[/red] {transcript_file}")
            raise typer.Exit(1)

        if not is_valid_meeting_date(meeting_date):
            console.print("[red]Invalid --meeting-date.[/red] Use YYYY-MM-DD.")
            raise typer.Exit(1)

        settings = get_settings()
        event_log = get_event_log()
        catalog = get_decision_catalog()
        runtime_store = get_runtime_decision_store()
        bus = get_a2a_bus() if publish_a2a_pings else None

        try:
            result = run_meeting_workflow(
                request=MeetingWorkflowRequest(
                    transcript_file=transcript_file,
                    project=project,
                    project_id=project_id,
                    meeting_title=meeting_title,
                    meeting_date=meeting_date,
                    prompts_dir=settings.paths.prompts_dir,
                    engine=engine,
                    adk_model=adk_model,
                    ping_owners=ping_owners,
                    publish_a2a_pings=publish_a2a_pings,
                    proactivity_level=settings.proactivity.level,
                    from_agent="meeting_close",
                ),
                vault_path=settings.paths.vault,
                db_path=settings.paths.db_path,
                event_log=event_log,
                decision_catalog=catalog,
                runtime_store=runtime_store,
                a2a_bus=bus,
            )
        except (ValueError, RuntimeError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        if json_out:
            typer.echo(json.dumps(_meeting_close_payload(result), indent=2))
            return

        _render_meeting_close_result(result)

    @meeting_app.command("prep")
    def meeting_prep(
        selector: Optional[str] = typer.Argument(
            None,
            help="Optional event id or summary/person selector; defaults to the next upcoming event.",  # noqa: E501
        ),
        project: Optional[str] = typer.Option(
            None, "--project", help="Optional project label for continuity context"
        ),
        project_id: Optional[str] = typer.Option(
            None, "--project-id", help="Optional project id for linked tasks and continuity"
        ),
        days: int = typer.Option(7, "--days", min=1, help="Calendar horizon in days"),
        mail_days: int = typer.Option(
            14, "--mail-days", min=1, help="How far back to search attendee email"
        ),
        max_emails: int = typer.Option(
            5, "--max-emails", min=1, help="Maximum attendee email items to include"
        ),
        all_calendars: bool = typer.Option(
            False, "--all", help="Include all configured Google calendars"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Prepare for an upcoming meeting using calendar, email, and project context."""
        settings = get_settings()
        payload = _build_meeting_prep_payload(
            settings=settings,
            selector=selector,
            project=project,
            project_id=project_id,
            days=days,
            mail_days=mail_days,
            max_emails=max_emails,
            all_calendars=all_calendars,
        )

        if payload.get("selected_event") is None:
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
            console.print("[red]No matching upcoming meeting found.[/red]")
            raise typer.Exit(1)

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        _render_meeting_prep(payload)
