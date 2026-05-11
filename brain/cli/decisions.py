"""Decision catalog commands."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.cli._factory import (
    console,
    get_a2a_bus,
    get_decision_catalog,
    get_decision_policy_catalog,
    get_event_log,
    get_runtime_decision_store,
)
from brain.config import get_settings
from brain.decisions import DecisionPolicyRecord
from brain.decisions.meeting_workflow import (
    MeetingWorkflowRequest,
    is_valid_meeting_date,
    run_meeting_workflow,
)


def _select_decision(
    rows: list[dict[str, Any]], *, selector: str | None, project: str | None
) -> dict[str, Any] | None:
    filtered = rows
    if project:
        filtered = [
            row
            for row in filtered
            if str(row.get("project") or "").strip().lower() == project.lower()
        ]
    if not filtered:
        return None
    if not selector:
        return filtered[0]
    needle = selector.strip().lower()
    for row in filtered:
        candidates = [
            str(row.get("decision_id") or ""),
            str(row.get("title") or ""),
            str(row.get("source_path") or ""),
        ]
        if any(needle in candidate.lower() for candidate in candidates if candidate):
            return row
    return None


def _decision_retrospective_payload(
    *, selector: str | None, project: str | None, limit: int
) -> dict[str, Any] | None:
    from brain.actions import GovernedActionStore
    from brain.projects.store import ProjectStore

    settings = get_settings()
    decision_rows = get_decision_catalog().list(project=project, limit=limit)
    selected = _select_decision(decision_rows, selector=selector, project=project)
    if selected is None:
        return None

    project_store = ProjectStore(settings.paths.db_path)
    action_store = GovernedActionStore(settings.paths.db_path)
    runtime_store = get_runtime_decision_store()
    projects = project_store.list_projects()
    project_map = {str(row.get("name") or "").strip().lower(): row for row in projects}
    linked_project = project_map.get(str(selected.get("project") or "").strip().lower())
    project_id = str((linked_project or {}).get("project_id") or "")

    commitments = (
        project_store.list_commitments(project_id=project_id)
        if project_id
        else [
            row
            for row in project_store.list_commitments()
            if str(row.get("origin_ref") or "") == str(selected.get("source_path") or "")
        ]
    )
    actions = action_store.list_actions(limit=200)
    commitment_ids = {str(row.get("commitment_id") or "") for row in commitments}
    linked_actions = [
        row
        for row in actions
        if (
            str((row.get("metadata") or {}).get("commitment_id") or "") in commitment_ids
            or str((row.get("metadata") or {}).get("project_id") or "") == project_id
            or str(row.get("source_ref") or "") == str(selected.get("source_path") or "")
        )
    ]
    recent_meetings = [
        row
        for row in runtime_store.query(decision_key="myra.meeting.extract", limit=50)
        if (row.get("metadata") or {}).get("project_id") == project_id
        or (
            selected.get("project")
            and (row.get("metadata") or {}).get("project") == selected.get("project")
        )
    ]

    open_commitments = [row for row in commitments if row.get("status") in {"open", "in_progress"}]
    done_commitments = [row for row in commitments if row.get("status") == "done"]
    today = datetime.now(timezone.utc).date().isoformat()
    stale_commitments = [
        row
        for row in open_commitments
        if str(row.get("due_date") or "") and str(row.get("due_date")) < today
    ]
    denied_actions = [row for row in linked_actions if row.get("approval_status") == "denied"]
    executed_actions = [row for row in linked_actions if row.get("status") == "executed"]
    pending_actions = [row for row in linked_actions if row.get("status") == "pending_approval"]

    if denied_actions or stale_commitments:
        assessment = "at_risk"
    elif done_commitments or executed_actions:
        assessment = "tracking_well"
    else:
        assessment = "insufficient_signal"

    recommendations: list[str] = []
    if stale_commitments:
        recommendations.append("Review stale commitments and unblock owners.")
    if denied_actions:
        recommendations.append("Review denied governed actions and decide whether to requeue.")
    if pending_actions:
        recommendations.append("Resolve pending approvals linked to this decision.")
    if not recommendations:
        recommendations.append("Continue monitoring linked commitments and execution outcomes.")

    return {
        "decision": {
            "decision_id": selected.get("decision_id"),
            "title": selected.get("title"),
            "project": selected.get("project"),
            "source_path": selected.get("source_path"),
            "rationale": selected.get("rationale"),
            "alternatives": json.loads(selected.get("alternatives_json") or "[]"),
            "impacted_entities": json.loads(selected.get("impacted_entities_json") or "[]"),
        },
        "project": linked_project,
        "summary": {
            "assessment": assessment,
            "commitment_count": len(commitments),
            "open_commitment_count": len(open_commitments),
            "done_commitment_count": len(done_commitments),
            "stale_commitment_count": len(stale_commitments),
            "governed_action_count": len(linked_actions),
            "pending_action_count": len(pending_actions),
            "denied_action_count": len(denied_actions),
            "executed_action_count": len(executed_actions),
            "recent_meeting_count": len(recent_meetings),
        },
        "linked_commitments": commitments[:10],
        "linked_actions": linked_actions[:10],
        "recent_meetings": [
            {
                "meeting_title": (row.get("metadata") or {}).get("meeting_title"),
                "meeting_date": (row.get("metadata") or {}).get("meeting_date"),
            }
            for row in recent_meetings[:5]
        ],
        "recommendations": recommendations,
    }


def register(decisions_app: typer.Typer) -> None:
    @decisions_app.command("extract")
    def decisions_extract(
        target: Path = typer.Argument(
            ..., help="Markdown file or directory to extract decisions from"
        ),
        project: Optional[str] = typer.Option(None, "--project", help="Optional project label"),
        glob: str = typer.Option("*.md", "--glob", help="Glob used when target is a directory"),
        recursive: bool = typer.Option(False, "--recursive", help="Recurse into subdirectories"),
        output_json: bool = typer.Option(False, "--json", help="Output batch report as JSON"),
    ):
        """Extract decision records into the local decision catalog."""
        if not target.exists():
            console.print(f"[red]File not found:[/red] {target}")
            raise typer.Exit(1)
        catalog = get_decision_catalog()
        files = [target]
        if target.is_dir():
            iterator = target.rglob(glob) if recursive else target.glob(glob)
            files = sorted(path for path in iterator if path.is_file())
        batch_rows: list[dict[str, object]] = []
        total = 0
        for md_file in files:
            try:
                records = catalog.extract_from_markdown(md_file, project=project)
                batch_rows.append(
                    {
                        "file": str(md_file),
                        "count": len(records),
                        "decision_ids": [r.decision_id for r in records],
                    }
                )
                total += len(records)
            except Exception as exc:
                batch_rows.append({"file": str(md_file), "count": 0, "error": str(exc)})

        if output_json:
            typer.echo(json.dumps({"files": batch_rows, "total": total}, indent=2))
        elif total == 0:
            console.print("[yellow]No decisions detected.[/yellow]")
        else:
            table = Table(title="Extracted decisions")
            table.add_column("File", style="magenta")
            table.add_column("Count", style="cyan")
            table.add_column("Status", style="white")
            for row in batch_rows:
                table.add_row(
                    str(row["file"]),
                    str(row["count"]),
                    "error" if row.get("error") else "ok",
                )
            console.print(table)
            console.print(f"[green]Total decisions:[/green] {total}")
        get_event_log().log_event(
            event_type="decisions.extract",
            actor="user",
            inputs={
                "target": str(target),
                "project": project,
                "glob": glob,
                "recursive": recursive,
            },
            outputs={"total": total, "files": len(batch_rows)},
            artifacts=[str(path) for path in files],
            status="completed",
        )

    @decisions_app.command("list")
    def decisions_list(
        project: Optional[str] = typer.Option(
            None, "--project", help="Project filter for catalog decisions"
        ),
        key: Optional[str] = typer.Option(
            None, "--key", help="Filter by runtime decision key (e.g. mkt.guardrail.evaluation)"
        ),
        limit: int = typer.Option(50, "--limit", help="Max rows"),
        since: Optional[str] = typer.Option(
            None, "--since", help="ISO datetime lower bound (for runtime decisions)"
        ),
    ):
        """List catalogued decisions or runtime decision records."""
        if key or since:
            store = get_runtime_decision_store()
            runtime_rows = store.query(decision_key=key, limit=limit, since=since)
            if not runtime_rows:
                console.print(
                    "[dim]No runtime decision records found"
                    + (f" for key '{key}'" if key else "")
                    + ".[/dim]"
                )
                return
            table = Table(title="Runtime Decision Records")
            table.add_column("Record ID", style="cyan")
            table.add_column("Key", style="white")
            table.add_column("Status", style="green")
            table.add_column("Confidence", style="yellow")
            table.add_column("Timestamp", style="dim")
            for r in runtime_rows:
                table.add_row(
                    r["record_id"],
                    r["decision_key"],
                    r["status"],
                    str(r["confidence"]),
                    r["timestamp"][:19],
                )
            console.print(table)
            get_event_log().log_event(
                event_type="decisions.list.runtime",
                actor="user",
                inputs={"key": key, "limit": limit, "since": since},
                outputs={"count": len(runtime_rows)},
                status="completed",
            )
            return

        catalog = get_decision_catalog()
        rows = catalog.list(project=project, limit=limit)
        if not rows:
            console.print("[dim]No decisions in catalog.[/dim]")
            return
        table = Table(title="Decision Catalog")
        table.add_column("Decision ID", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Source", style="magenta")
        table.add_column("Project", style="dim")
        for row in rows:
            table.add_row(
                row["decision_id"], row["title"][:90], row["source_path"], row.get("project") or ""
            )
        console.print(table)
        get_event_log().log_event(
            event_type="decisions.list",
            actor="user",
            inputs={"project": project, "limit": limit},
            outputs={"count": len(rows)},
            status="completed",
        )

    @decisions_app.command("meeting")
    def decisions_meeting(
        transcript_file: Path = typer.Argument(..., help="Meeting notes/transcript file"),
        project: Optional[str] = typer.Option(None, "--project", help="Optional project label"),
        project_id: Optional[str] = typer.Option(
            None,
            "--project-id",
            help="Optional project id for scheduled follow-up tasks",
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
        engine: str = typer.Option(
            "auto",
            "--engine",
            help="Workflow engine: auto|local|adk",
        ),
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
            help="Also publish owner pings to local A2A queue",
        ),
    ):
        """Extract decisions/actions/questions from a meeting transcript."""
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

        console.print(
            f"[green]Extracted:[/green] {result.decisions_count} decisions, "
            f"{result.actions_count} actions, {result.questions_count} open questions"
        )
        console.print(f"[cyan]Decision artifact:[/cyan] {result.decision_artifact}")
        console.print(f"[cyan]Follow-ups artifact:[/cyan] {result.followups_artifact}")
        if result.ping_artifact:
            console.print(f"[cyan]Owner pings artifact:[/cyan] {result.ping_artifact}")
        if result.a2a_ping_count:
            console.print(f"[cyan]A2A pings published:[/cyan] {result.a2a_ping_count}")
        console.print(f"[dim]Runtime record:[/dim] {result.runtime_record_id}")

        if result.created_commitments:
            table = Table(title="Created Commitments")
            table.add_column("Commitment ID", style="cyan")
            table.add_column("Task ID", style="blue")
            table.add_column("Title", style="white")
            table.add_column("Owner", style="magenta")
            table.add_column("Due", style="dim")
            for task in result.created_commitments:
                table.add_row(
                    task["commitment_id"],
                    task["task_id"],
                    task["title"][:72],
                    task["owner"],
                    task["due_date"],
                )
            console.print(table)
        if result.governed_actions:
            governed = Table(title="Governed Outbound Actions")
            governed.add_column("Action ID", style="cyan")
            governed.add_column("Type", style="blue")
            governed.add_column("Target", style="magenta")
            governed.add_column("Status", style="yellow")
            governed.add_column("Approval", style="green")
            for action in result.governed_actions:
                governed.add_row(
                    action["action_id"],
                    action["action_type"],
                    action["target"],
                    action["status"],
                    action["approval_status"],
                )
            console.print(governed)

    @decisions_app.command("retrospective")
    def decisions_retrospective(
        selector: Optional[str] = typer.Argument(
            None,
            help="Optional decision id/title selector; defaults to the latest decision.",
        ),
        project: Optional[str] = typer.Option(None, "--project", help="Optional project filter"),
        limit: int = typer.Option(50, "--limit", help="Max decision rows to inspect"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Review downstream execution signals for one persisted decision."""
        payload = _decision_retrospective_payload(selector=selector, project=project, limit=limit)
        if payload is None:
            console.print("[red]No matching decision found.[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        decision = payload["decision"]
        summary = payload["summary"]
        console.print(f"[bold]{decision['title']}[/bold] ({decision['decision_id']})")
        if decision.get("project"):
            console.print(f"  Project: {decision['project']}")
        if decision.get("source_path"):
            console.print(f"  Source: {decision['source_path']}")
        console.print(f"  Assessment: [cyan]{summary['assessment']}[/cyan]")
        if decision.get("rationale"):
            console.print(f"  Rationale: {decision['rationale']}")
        if decision.get("alternatives"):
            console.print(f"  Alternatives: {', '.join(decision['alternatives'])}")
        if decision.get("impacted_entities"):
            console.print(f"  Impacted: {', '.join(decision['impacted_entities'])}")

        signals = Table(title="Outcome Signals")
        signals.add_column("Metric", style="cyan")
        signals.add_column("Value", style="white")
        for key in (
            "open_commitment_count",
            "done_commitment_count",
            "stale_commitment_count",
            "pending_action_count",
            "denied_action_count",
            "executed_action_count",
            "recent_meeting_count",
        ):
            signals.add_row(key, str(summary[key]))
        console.print(signals)

        if payload["linked_commitments"]:
            console.print("[bold]Linked Commitments[/bold]")
            for row in payload["linked_commitments"][:5]:
                console.print(
                    f"  • {row['title']} [dim](status={row.get('status')} due={row.get('due_date') or '-'} owner={row.get('owner') or '-'})[/dim]"  # noqa: E501
                )
        if payload["linked_actions"]:
            console.print("[bold]Linked Governed Actions[/bold]")
            for row in payload["linked_actions"][:5]:
                console.print(
                    f"  • {row['action_type']} {row['title']} [dim](status={row.get('status')} approval={row.get('approval_status')})[/dim]"  # noqa: E501
                )
        if payload["recommendations"]:
            console.print("[bold]Recommendations[/bold]")
            for row in payload["recommendations"]:
                console.print(f"  • {row}")

    @decisions_app.command("policy-upsert")
    def decisions_policy_upsert(
        policy_id: str = typer.Argument(...),
        strategy: str = typer.Option("default", "--strategy"),
        min_confidence: float = typer.Option(0.5, "--min-confidence"),
        require_evidence: bool = typer.Option(True, "--require-evidence/--no-require-evidence"),
        require_human_approval: bool = typer.Option(
            False, "--require-human-approval/--no-require-human-approval"
        ),
    ):
        get_decision_policy_catalog().upsert(
            DecisionPolicyRecord(
                policy_id=policy_id,
                strategy=strategy,
                min_confidence=min_confidence,
                require_evidence=require_evidence,
                require_human_approval=require_human_approval,
            )
        )
        console.print(f"[green]Decision policy upserted:[/green] {policy_id}")

    @decisions_app.command("policy-list")
    def decisions_policy_list(status: Optional[str] = typer.Option("active", "--status")):
        rows = get_decision_policy_catalog().list(status=status)
        console.print(JSON(json.dumps(rows, indent=2)))
