"""Project management commands."""

import json
from typing import Any, Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_decision_catalog,
    get_event_log,
    get_runtime_decision_store,
)


def _build_project_brief_payload(
    *,
    project: Any,
    commitment_rows: list[dict[str, Any]],
    task_rows: list[dict[str, Any]],
    decision_rows: list[dict[str, Any]],
    meeting_rows: list[dict[str, Any]],
    knowledge_rows: list[dict[str, Any]] | None = None,
    member_rows: list[dict[str, Any]] | None = None,
    session_rows: list[dict[str, Any]] | None = None,
    context_health: dict[str, Any] | None = None,
) -> dict[str, Any]:
    knowledge_rows = knowledge_rows or []
    member_rows = member_rows or []
    session_rows = session_rows or []
    context_health = context_health or {}
    open_commitments = [
        row for row in commitment_rows if row.get("status") in {"open", "in_progress"}
    ]
    completed_commitments = [row for row in commitment_rows if row.get("status") == "done"]
    open_tasks = [row for row in task_rows if row.get("status") in {"pending", "in_progress"}]
    completed_tasks = [row for row in task_rows if row.get("status") == "done"]
    latest_meeting = meeting_rows[0] if meeting_rows else None

    related_artifacts: list[str] = []
    for row in decision_rows:
        source_path = str(row.get("source_path") or "")
        if source_path and source_path not in related_artifacts:
            related_artifacts.append(source_path)
    if latest_meeting:
        metadata = latest_meeting.get("metadata") or {}
        for key in ("catalog_artifact", "followup_artifact", "ping_artifact"):
            path = str(metadata.get(key) or "")
            if path and path not in related_artifacts:
                related_artifacts.append(path)

    latest_meeting_payload = None
    if latest_meeting:
        metadata = latest_meeting.get("metadata") or {}
        output = latest_meeting.get("output") or {}
        selected = output.get("selected") or {}
        latest_meeting_payload = {
            "record_id": latest_meeting.get("record_id"),
            "meeting_title": metadata.get("meeting_title"),
            "meeting_date": metadata.get("meeting_date"),
            "catalog_artifact": metadata.get("catalog_artifact"),
            "followups_artifact": metadata.get("followup_artifact"),
            "ping_artifact": metadata.get("ping_artifact") or None,
            "engine": metadata.get("engine"),
            "decision_count": selected.get("decision_count"),
            "action_count": selected.get("action_count"),
            "question_count": selected.get("question_count"),
            "task_count": selected.get("task_count"),
            "source_refs": latest_meeting.get("evidence_refs") or [],
        }

    return {
        "project": project.to_dict(),
        "summary": {
            "open_commitment_count": len(open_commitments),
            "completed_commitment_count": len(completed_commitments),
            "open_task_count": len(open_tasks),
            "completed_task_count": len(completed_tasks),
            "decision_count": len(decision_rows),
            "meeting_count": len(meeting_rows),
            "related_artifact_count": len(related_artifacts),
            "knowledge_source_count": len(knowledge_rows),
            "member_count": len(member_rows),
            "linked_session_count": len(session_rows),
            "has_instructions": bool(str(getattr(project, "instructions", "") or "").strip()),
            "context_health_status": context_health.get("status"),
            "context_health_score": context_health.get("score"),
            "context_health_recommendation_count": len(context_health.get("recommendations") or []),
        },
        "project_workspace": {
            "instructions": getattr(project, "instructions", ""),
            "visibility": getattr(project, "visibility", "private"),
            "knowledge_mode": getattr(project, "knowledge_mode", "curated"),
            "knowledge_sources": knowledge_rows,
            "members": member_rows,
            "sessions": session_rows,
        },
        "context_health": context_health,
        "latest_meeting": latest_meeting_payload,
        "recent_decisions": [
            {
                "decision_id": row.get("decision_id"),
                "title": row.get("title"),
                "source_path": row.get("source_path"),
                "line_no": row.get("line_no"),
            }
            for row in decision_rows
        ],
        "next_actions": [
            {
                "commitment_id": row.get("commitment_id"),
                "task_id": row.get("task_id"),
                "title": row.get("title"),
                "owner": row.get("owner"),
                "priority": row.get("priority"),
                "due_date": row.get("due_date"),
                "status": row.get("status"),
            }
            for row in open_commitments
        ],
        "recent_completed": [
            {
                "commitment_id": row.get("commitment_id"),
                "task_id": row.get("task_id"),
                "title": row.get("title"),
                "owner": row.get("owner"),
                "priority": row.get("priority"),
                "due_date": row.get("due_date"),
                "status": row.get("status"),
            }
            for row in completed_commitments[:5]
        ],
        "related_artifacts": related_artifacts,
    }


def _render_project_brief(payload: dict[str, Any]) -> None:
    project = payload["project"]
    summary = payload["summary"]
    latest_meeting = payload.get("latest_meeting")
    decisions = payload.get("recent_decisions") or []
    next_actions = payload.get("next_actions") or []
    related_artifacts = payload.get("related_artifacts") or []

    console.print(f"[bold]{project['name']}[/bold] ({project['project_id']})")
    console.print(f"  Status: {project['status']} | Priority: {project['priority']}")
    if project.get("deadline"):
        console.print(f"  Deadline: {project['deadline']}")
    console.print(
        f"  Continuity: {summary['decision_count']} decisions, {summary.get('open_commitment_count', 0)} open commitments, {summary['meeting_count']} meeting records"  # noqa: E501
    )
    workspace = payload.get("project_workspace") or {}
    console.print(
        "  Workspace: "
        f"{summary.get('knowledge_source_count', 0)} knowledge sources, "
        f"{summary.get('linked_session_count', 0)} linked sessions, "
        f"visibility={workspace.get('visibility') or 'private'}"
    )
    context_health = payload.get("context_health") or {}
    if context_health:
        console.print(
            "  Context health: "
            f"{context_health.get('status') or 'unknown'} "
            f"score={context_health.get('score') or 0} "
            f"recommendations={len(context_health.get('recommendations') or [])}"
        )
    if summary.get("has_instructions"):
        console.print("  Instructions: configured")

    if latest_meeting:
        console.print("")
        console.print("[bold]Latest Meeting[/bold]")
        console.print(
            f"  {latest_meeting.get('meeting_title') or '(untitled)'} on {latest_meeting.get('meeting_date') or 'unknown date'}"  # noqa: E501
        )
        console.print(
            f"  Decisions: {latest_meeting.get('decision_count') or 0} | "
            f"Commitments: {latest_meeting.get('action_count') or 0} | "
            f"Questions: {latest_meeting.get('question_count') or 0}"
        )
        if latest_meeting.get("catalog_artifact"):
            console.print(f"  Decision artifact: {latest_meeting['catalog_artifact']}")
        if latest_meeting.get("followups_artifact"):
            console.print(f"  Follow-ups artifact: {latest_meeting['followups_artifact']}")

    if next_actions:
        console.print("\n[bold]Next Actions[/bold]")
        for row in next_actions[:3]:
            console.print(
                f"  • {row['title']} [dim]owner={row.get('owner') or '-'} due={row.get('due_date') or '-'}[/dim]"  # noqa: E501
            )
        table = Table(title=f"Next Actions ({len(next_actions)})")
        table.add_column("Commitment ID", style="cyan")
        table.add_column("Task ID", style="blue")
        table.add_column("Title", style="white")
        table.add_column("Owner", style="magenta")
        table.add_column("Priority", style="yellow")
        table.add_column("Due", style="green")
        for row in next_actions:
            table.add_row(
                str(row.get("commitment_id") or ""),
                str(row.get("task_id") or ""),
                str(row["title"])[:72],
                str(row["owner"] or ""),
                str(row["priority"] or ""),
                str(row["due_date"] or ""),
            )
        console.print(table)
    else:
        console.print("\n[dim]No open actions linked to this project.[/dim]")

    if decisions:
        console.print("\n[bold]Recent Decisions[/bold]")
        for row in decisions[:5]:
            console.print(f"  • {row['title']} [dim]({row['source_path']})[/dim]")

    if related_artifacts:
        console.print("\n[bold]Related Artifacts[/bold]")
        for artifact in related_artifacts[:6]:
            console.print(f"  • {artifact}")


def _parse_json_object(raw: str | None, *, label: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        console.print(f"[red]Invalid {label} JSON:[/red] {exc}")
        raise typer.Exit(1) from exc
    if not isinstance(value, dict):
        console.print(f"[red]{label} must be a JSON object.[/red]")
        raise typer.Exit(1)
    return value


def register(projects_app: typer.Typer) -> None:
    @projects_app.command("create")
    def projects_create(
        name: str = typer.Argument(..., help="Project name"),
        description: str = typer.Option("", "--description", "-d", help="Project description"),
        priority: str = typer.Option(
            "medium", "--priority", "-p", help="Priority: low|medium|high|critical"
        ),
        deadline: Optional[str] = typer.Option(None, "--deadline", help="Deadline (YYYY-MM-DD)"),
        instructions: str = typer.Option(
            "", "--instructions", help="Project-specific response and operating instructions"
        ),
        visibility: str = typer.Option(
            "private", "--visibility", help="Workspace visibility: private|shared|organization"
        ),
        knowledge_mode: str = typer.Option(
            "curated", "--knowledge-mode", help="Knowledge mode: curated|retrieval"
        ),
        goal: Optional[list[str]] = typer.Option(None, "--goal", help="Project goal (repeatable)"),
    ):
        """Create a new project."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        project = store.create_project(
            name=name,
            description=description,
            priority=priority,
            deadline=deadline,
            goals=goal or [],
            instructions=instructions,
            visibility=visibility,
            knowledge_mode=knowledge_mode,
        )
        console.print(f"[green]Project created:[/green] {project.project_id}")
        console.print(f"  Name: {project.name}")
        console.print(f"  Priority: {project.priority}")
        console.print(f"  Visibility: {project.visibility}")
        if project.instructions:
            console.print("  Instructions: configured")
        if project.deadline:
            console.print(f"  Deadline: {project.deadline}")
        get_event_log().log_event(
            event_type="projects.create",
            actor="user",
            inputs={"name": name, "priority": priority, "visibility": visibility},
            outputs={"project_id": project.project_id},
            status="completed",
        )

    @projects_app.command("list")
    def projects_list_cmd(
        status: Optional[str] = typer.Option(None, "--status", "-s", help="Filter by status"),
    ):
        """List all projects."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        rows = store.list_projects(status=status)
        if not rows:
            console.print("[dim]No projects found.[/dim]")
            return
        table = Table(title="Projects")
        table.add_column("ID", style="cyan")
        table.add_column("Name", style="white")
        table.add_column("Status", style="green")
        table.add_column("Priority", style="magenta")
        table.add_column("Visibility", style="blue")
        table.add_column("Deadline", style="dim")
        for r in rows:
            table.add_row(
                r["project_id"],
                r["name"],
                r["status"],
                r["priority"],
                str(r.get("visibility") or "private"),
                r.get("deadline") or "",
            )
        console.print(table)

    @projects_app.command("status")
    def projects_status(
        project_id: Optional[str] = typer.Argument(None, help="Project ID (omit for all)"),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Show project status."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        if project_id:
            project = store.get_project(project_id)
            if project is None:
                console.print(f"[red]Project not found:[/red] {project_id}")
                raise typer.Exit(1)
            if json_out:
                console.print(JSON(json.dumps(project.to_dict(), indent=2)))
            else:
                console.print(f"[bold]{project.name}[/bold] ({project.project_id})")
                console.print(f"  Status: {project.status} | Priority: {project.priority}")
                console.print(
                    f"  Visibility: {project.visibility} | Knowledge: {project.knowledge_mode}"
                )
                if project.instructions:
                    console.print("  Instructions: configured")
                if project.deadline:
                    console.print(f"  Deadline: {project.deadline}")
                if project.goals:
                    console.print("  Goals:")
                    for g in project.goals:
                        console.print(f"    - {g}")
                if project.milestones:
                    console.print("  Milestones:")
                    for m in project.milestones:
                        console.print(f"    - [{m.status}] {m.title}")
        else:
            rows = store.list_projects()
            if json_out:
                console.print(JSON(json.dumps(rows, indent=2)))
            elif not rows:
                console.print("[dim]No projects.[/dim]")
            else:
                for r in rows:
                    console.print(
                        f"  {r['project_id']}: {r['name']} [{r['status']}] {r['priority']}"
                    )

    @projects_app.command("update")
    def projects_update(
        project_id: str = typer.Argument(..., help="Project ID"),
        status: Optional[str] = typer.Option(None, "--status", "-s", help="New status"),
        priority: Optional[str] = typer.Option(None, "--priority", "-p", help="New priority"),
        description: Optional[str] = typer.Option(
            None, "--description", "-d", help="New description"
        ),
        deadline: Optional[str] = typer.Option(None, "--deadline", help="New deadline"),
        instructions: Optional[str] = typer.Option(
            None, "--instructions", help="Replace project instructions"
        ),
        visibility: Optional[str] = typer.Option(
            None, "--visibility", help="Workspace visibility: private|shared|organization"
        ),
        knowledge_mode: Optional[str] = typer.Option(
            None, "--knowledge-mode", help="Knowledge mode: curated|retrieval"
        ),
        add_milestone: Optional[str] = typer.Option(
            None, "--add-milestone", help="Add milestone title"
        ),
        milestone_due: Optional[str] = typer.Option(
            None, "--milestone-due", help="Milestone due date"
        ),
    ):
        """Update a project."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        updated = store.update_project(
            project_id=project_id,
            status=status,
            priority=priority,
            description=description,
            deadline=deadline,
            instructions=instructions,
            visibility=visibility,
            knowledge_mode=knowledge_mode,
        )
        if add_milestone:
            ms = store.add_milestone(
                project_id=project_id, title=add_milestone, due_date=milestone_due
            )
            console.print(f"[green]Milestone added:[/green] {ms.milestone_id} - {ms.title}")
        if updated:
            console.print(f"[green]Project updated:[/green] {project_id}")
        elif not add_milestone:
            console.print("[dim]No changes specified.[/dim]")

    @projects_app.command("brief")
    def projects_brief(
        project_id: str = typer.Argument(..., help="Project ID"),
        task_limit: int = typer.Option(10, "--task-limit", help="Max commitments/tasks to inspect"),
        decision_limit: int = typer.Option(10, "--decision-limit", help="Max decisions to inspect"),
        meeting_limit: int = typer.Option(
            25, "--meeting-limit", help="Max meeting records to inspect"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Show where a project stands based on linked commitments, decisions, and meetings."""
        from brain.projects.context_audit import audit_project_context
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        project = store.get_project(project_id)
        if project is None:
            console.print(f"[red]Project not found:[/red] {project_id}")
            raise typer.Exit(1)

        commitment_rows = store.list_commitments(project_id=project_id)[:task_limit]
        task_rows = store.list_tasks(project_id=project_id)[:task_limit]
        decision_rows = get_decision_catalog().list(project=project.name, limit=decision_limit)
        meeting_rows = [
            row
            for row in get_runtime_decision_store().query(
                decision_key="myra.meeting.extract",
                limit=meeting_limit,
            )
            if (row.get("metadata") or {}).get("project_id") == project_id
            or (row.get("metadata") or {}).get("project") == project.name
        ]

        payload = _build_project_brief_payload(
            project=project,
            commitment_rows=commitment_rows,
            task_rows=task_rows,
            decision_rows=decision_rows,
            meeting_rows=meeting_rows,
            knowledge_rows=store.list_knowledge_sources(project_id=project_id),
            member_rows=store.list_members(project_id=project_id),
            session_rows=store.list_sessions(project_id=project_id),
            context_health=audit_project_context(settings, project_id),
        )

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        _render_project_brief(payload)

    @projects_app.command("context")
    def projects_context(
        project_id: str = typer.Argument(..., help="Project ID"),
        max_sources: int = typer.Option(8, "--max-sources", min=0, help="Max knowledge sources"),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Compile project instructions and scoped knowledge for chat context."""
        from brain.projects.workspace import compile_project_workspace_context

        settings = _ensure_initialized()
        try:
            compiled = compile_project_workspace_context(
                settings,
                project_id,
                max_sources=max_sources,
                include_members=True,
            )
        except KeyError:
            console.print(f"[red]Project not found:[/red] {project_id}")
            raise typer.Exit(1)

        if json_out:
            typer.echo(
                json.dumps(
                    {**compiled.payload, "context_text": compiled.text},
                    indent=2,
                )
            )
            return
        console.print(compiled.text)

    @projects_app.command("context-audit")
    def projects_context_audit(
        project_id: str = typer.Argument(..., help="Project ID"),
        knowledge_source_limit: int = typer.Option(
            12,
            "--knowledge-source-limit",
            min=1,
            help="Warn when active project sources exceed this count",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Audit whether a project has enough layered context for reliable chat."""
        from brain.projects.context_audit import audit_project_context

        settings = _ensure_initialized()
        try:
            payload = audit_project_context(
                settings,
                project_id,
                knowledge_source_limit=knowledge_source_limit,
            )
        except KeyError:
            console.print(f"[red]Project not found:[/red] {project_id}")
            raise typer.Exit(1)

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        project = payload["project"]
        console.print(
            f"[bold]{project['name']}[/bold] ({project['project_id']}) "
            f"status={payload['status']} score={payload['score']}"
        )
        table = Table(title="Context Layers")
        table.add_column("Layer", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Score", justify="right")
        table.add_column("Finding", style="white")
        table.add_column("Recommendation", style="yellow")
        for row in payload["layers"]:
            table.add_row(
                str(row["layer"]),
                str(row["status"]),
                f"{float(row['score']):.2f}",
                str(row["message"]),
                str(row.get("recommendation") or ""),
            )
        console.print(table)

    knowledge_app = typer.Typer(help="Project knowledge-base operations.")

    @knowledge_app.command("add")
    def project_knowledge_add(
        project_id: str = typer.Argument(..., help="Project ID"),
        source_ref: str = typer.Argument(
            ..., help="File path, URL, context-pack id, or source ref"
        ),
        source_type: str = typer.Option(
            "file", "--type", help="Source type: file|url|text|wiki|memory|context_pack"
        ),
        title: str = typer.Option("", "--title", help="Display title"),
        summary: str = typer.Option("", "--summary", help="Short source summary"),
        tag: Optional[list[str]] = typer.Option(None, "--tag", help="Source tag (repeatable)"),
        metadata_json: Optional[str] = typer.Option(
            None, "--metadata-json", help="Extra metadata JSON object"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Add or update a scoped knowledge source for a project."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        if store.get_project(project_id) is None:
            console.print(f"[red]Project not found:[/red] {project_id}")
            raise typer.Exit(1)
        source = store.add_knowledge_source(
            project_id,
            source_ref,
            source_type=source_type,
            title=title,
            summary=summary,
            tags=tag or [],
            metadata=_parse_json_object(metadata_json, label="metadata"),
        )
        payload = source.model_dump()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Knowledge source linked:[/green] {source.source_id}")
        console.print(f"  Project: {project_id}")
        console.print(f"  Source: {source.source_type} {source.source_ref}")

    @knowledge_app.command("list")
    def project_knowledge_list(
        project_id: str = typer.Argument(..., help="Project ID"),
        include_inactive: bool = typer.Option(
            False, "--include-inactive", help="Include inactive sources"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """List scoped knowledge sources for a project."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        rows = store.list_knowledge_sources(
            project_id,
            status=None if include_inactive else "active",
        )
        if json_out:
            typer.echo(json.dumps({"project_id": project_id, "knowledge_sources": rows}, indent=2))
            return
        if not rows:
            console.print("[dim]No project knowledge sources.[/dim]")
            return
        table = Table(title=f"Project Knowledge: {project_id}")
        table.add_column("ID", style="cyan")
        table.add_column("Type", style="blue")
        table.add_column("Title", style="white")
        table.add_column("Source", style="dim")
        table.add_column("Status", style="green")
        for row in rows:
            table.add_row(
                str(row.get("source_id") or ""),
                str(row.get("source_type") or ""),
                str(row.get("title") or ""),
                str(row.get("source_ref") or "")[:72],
                str(row.get("status") or ""),
            )
        console.print(table)

    members_app = typer.Typer(help="Project access and collaboration metadata.")

    @members_app.command("add")
    def project_members_add(
        project_id: str = typer.Argument(..., help="Project ID"),
        member_id: str = typer.Argument(..., help="Member id or email"),
        role: str = typer.Option("can_use", "--role", help="Role: can_use|can_edit|owner"),
        display_name: str = typer.Option("", "--name", help="Display name"),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Add or update a project member."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        if store.get_project(project_id) is None:
            console.print(f"[red]Project not found:[/red] {project_id}")
            raise typer.Exit(1)
        member = store.add_member(
            project_id,
            member_id,
            display_name=display_name,
            role=role,
        )
        payload = member.model_dump()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Member linked:[/green] {member.member_id} ({member.role})")

    @members_app.command("list")
    def project_members_list(
        project_id: str = typer.Argument(..., help="Project ID"),
        include_inactive: bool = typer.Option(
            False, "--include-inactive", help="Include inactive members"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """List project members and access roles."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        rows = store.list_members(project_id, status=None if include_inactive else "active")
        if json_out:
            typer.echo(json.dumps({"project_id": project_id, "members": rows}, indent=2))
            return
        if not rows:
            console.print("[dim]No project members.[/dim]")
            return
        table = Table(title=f"Project Members: {project_id}")
        table.add_column("Member", style="cyan")
        table.add_column("Name", style="white")
        table.add_column("Role", style="green")
        table.add_column("Status", style="dim")
        for row in rows:
            table.add_row(
                str(row.get("member_id") or ""),
                str(row.get("display_name") or ""),
                str(row.get("role") or ""),
                str(row.get("status") or ""),
            )
        console.print(table)

    sessions_app = typer.Typer(help="Project chat-session links.")

    @sessions_app.command("link")
    def project_sessions_link(
        project_id: str = typer.Argument(..., help="Project ID"),
        session_id: str = typer.Argument(..., help="Chat or background session ID"),
        title: str = typer.Option("", "--title", help="Session title"),
        role: str = typer.Option("chat", "--role", help="Session role"),
        metadata_json: Optional[str] = typer.Option(
            None, "--metadata-json", help="Extra metadata JSON object"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Link an existing session to a project workspace."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        if store.get_project(project_id) is None:
            console.print(f"[red]Project not found:[/red] {project_id}")
            raise typer.Exit(1)
        link = store.link_session(
            project_id,
            session_id,
            title=title,
            role=role,
            metadata=_parse_json_object(metadata_json, label="metadata"),
        )
        payload = link.model_dump()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Session linked:[/green] {session_id} -> {project_id}")

    @sessions_app.command("list")
    def project_sessions_list(
        project_id: str = typer.Argument(..., help="Project ID"),
        limit: int = typer.Option(20, "--limit", min=1, help="Max sessions"),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """List chat sessions linked to a project workspace."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        rows = ProjectStore(settings.paths.db_path).list_sessions(project_id, limit=limit)
        if json_out:
            typer.echo(json.dumps({"project_id": project_id, "sessions": rows}, indent=2))
            return
        if not rows:
            console.print("[dim]No linked project sessions.[/dim]")
            return
        table = Table(title=f"Project Sessions: {project_id}")
        table.add_column("Session", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Role", style="green")
        table.add_column("Updated", style="dim")
        for row in rows:
            table.add_row(
                str(row.get("session_id") or ""),
                str(row.get("title") or ""),
                str(row.get("role") or ""),
                str(row.get("updated_at") or ""),
            )
        console.print(table)

    projects_app.add_typer(knowledge_app, name="knowledge")
    projects_app.add_typer(members_app, name="members")
    projects_app.add_typer(sessions_app, name="sessions")
