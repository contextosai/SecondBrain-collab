"""Workflow automation commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import typer
from rich.table import Table

from brain.agent.tools import AgentToolRegistry
from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_event_log,
    get_file_hash_store,
    get_retriever,
    get_vector_store,
)
from brain.policies import PermissionMode
from brain.web import ADKSearchClient
from brain.workflows import WorkflowRegistry, WorkflowRunner
from brain.workflows.automations import WorkflowAutomationStore
from brain.workflows.scheduler import Scheduler
from brain.workflows.spec import lint_workflow_file


def register(workflow_app: typer.Typer) -> None:
    automations_app = typer.Typer(help="Recurring workflow-native automations.")
    workflow_app.add_typer(automations_app, name="automations")

    @workflow_app.command("list")
    def workflow_list(
        include_disabled: bool = typer.Option(False, "--all", help="Include disabled workflows"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List workflow specs from committed + overlay paths."""
        registry = _get_registry()
        rows = registry.list_workflows(include_disabled=include_disabled)
        payload = [
            {
                "id": row.spec.id,
                "version": row.spec.version,
                "title": row.spec.title,
                "owner": row.spec.owner,
                "tags": row.spec.tags,
                "source_path": row.source_path,
            }
            for row in rows
        ]

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        if not payload:
            console.print("[dim]No workflows found.[/dim]")
            return

        table = Table(title=f"Workflows ({len(payload)})")
        table.add_column("ID", style="cyan")
        table.add_column("Version", style="magenta")
        table.add_column("Title", style="white")
        table.add_column("Owner", style="green")
        table.add_column("Source", style="dim")
        for row in payload:
            table.add_row(
                row["id"],
                row["version"],
                row["title"],
                row.get("owner") or "",
                row["source_path"],
            )
        console.print(table)

    @workflow_app.command("show")
    def workflow_show(
        workflow_id: str = typer.Argument(..., help="Workflow id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one workflow spec."""
        registry = _get_registry()
        row = registry.get_workflow(workflow_id, include_disabled=True)
        if row is None:
            console.print(f"[red]Unknown workflow:[/red] {workflow_id}")
            raise typer.Exit(1)

        payload = row.spec.model_dump(mode="json")
        payload["source_path"] = row.source_path
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(f"[bold]{row.spec.id}[/bold] v{row.spec.version}")
        console.print(row.spec.title)
        if row.spec.description:
            console.print(f"[dim]{row.spec.description}[/dim]")
        console.print(f"Steps: {len(row.spec.steps)}")
        console.print(f"Source: {row.source_path}")

    @workflow_app.command("lint")
    def workflow_lint(
        path: str | None = typer.Option(None, "--path", help="Workflow file or directory"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Lint workflow specs."""
        files: list[Path] = []
        if path:
            candidate = Path(path)
            if candidate.is_dir():
                for suffix in ("*.yaml", "*.yml", "*.json"):
                    files.extend(candidate.rglob(suffix))
            else:
                files = [candidate]
        else:
            registry = _get_registry()
            files = [
                Path(row.source_path) for row in registry.list_workflows(include_disabled=True)
            ]

        files = sorted({file.resolve() for file in files if file.exists()})
        results = [lint_workflow_file(file) for file in files]
        payload = [row.model_dump(mode="json") for row in results]
        ok = all(row.valid for row in results)

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not ok:
                raise typer.Exit(1)
            return

        if not results:
            console.print("[yellow]No workflow files to lint.[/yellow]")
            return

        for row in results:
            style = "green" if row.valid else "red"
            console.print(f"[{style}]{'PASS' if row.valid else 'FAIL'}[/{style}] {row.path}")
            for error in row.errors:
                console.print(f"  - {error}")
        if not ok:
            raise typer.Exit(1)

    @workflow_app.command("run")
    def workflow_run(
        workflow_id: str = typer.Argument(..., help="Workflow id"),
        inputs: list[str] = typer.Option([], "--input", help="Input key=value", show_default=False),
        input_json: Path | None = typer.Option(
            None, "--input-json", help="JSON file with workflow inputs"
        ),
        session_id: str | None = typer.Option(
            None, "--session-id", help="Optional session id for trace lineage"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run one workflow spec by id."""
        settings = _ensure_initialized()
        registry = _get_registry()
        row = registry.get_workflow(workflow_id)
        if row is None:
            console.print(f"[red]Unknown or disabled workflow:[/red] {workflow_id}")
            raise typer.Exit(1)

        payload_inputs = _parse_input_pairs(inputs)
        if input_json is not None:
            loaded = json.loads(input_json.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise typer.BadParameter("--input-json must contain a JSON object")
            payload_inputs.update(loaded)

        runner = _build_runner(settings)
        summary = runner.run(
            workflow=row.spec,
            inputs=payload_inputs,
            session_id=session_id,
        )

        if json_out:
            typer.echo(json.dumps(summary, indent=2, default=str))
        else:
            status = summary.get("status")
            style = "green" if status == "completed" else "red"
            console.print(f"[{style}]Workflow {workflow_id}: {status}[/{style}]")
            console.print(f"Run id: {summary.get('run_id')}")
            if summary.get("error"):
                console.print(f"[red]Error:[/red] {summary['error']}")
            artifacts = summary.get("artifacts") or []
            if artifacts:
                console.print("Artifacts:")
                for item in artifacts:
                    console.print(f"- {item}")
        if str(summary.get("status")) != "completed":
            raise typer.Exit(1)

    @workflow_app.command("disable")
    def workflow_disable(workflow_id: str = typer.Argument(..., help="Workflow id")) -> None:
        """Disable a workflow in SQLite state."""
        registry = _get_registry()
        if not registry.set_enabled(workflow_id, False):
            raise typer.Exit(1)
        console.print(f"[yellow]Disabled workflow:[/yellow] {workflow_id}")

    @workflow_app.command("enable")
    def workflow_enable(workflow_id: str = typer.Argument(..., help="Workflow id")) -> None:
        """Enable a workflow in SQLite state."""
        registry = _get_registry()
        if not registry.set_enabled(workflow_id, True):
            raise typer.Exit(1)
        console.print(f"[green]Enabled workflow:[/green] {workflow_id}")

    @workflow_app.command("schedule")
    def workflow_schedule(
        title: str = typer.Argument(..., help="Task title"),
        due: Optional[str] = typer.Option(
            None, "--due", help="Due date (ISO or relative: +1d, +1w)"
        ),
        recurrence: Optional[str] = typer.Option(
            None, "--recurrence", help="Recurrence: daily|weekly|monthly"
        ),
        priority: str = typer.Option(
            "medium", "--priority", "-p", help="Priority: low|medium|high|critical"
        ),
        project_id: Optional[str] = typer.Option(None, "--project", help="Associated project ID"),
    ):
        """Schedule a task with optional recurrence."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        scheduler = Scheduler(settings.paths.db_path)
        due_date = scheduler.parse_relative_date(due) if due else None
        task = store.create_task(
            title=title,
            priority=priority,
            due_date=due_date,
            recurrence=recurrence,
            project_id=project_id,
        )
        console.print(f"[green]Task scheduled:[/green] {task.task_id}")

    @workflow_app.command("tasks")
    def workflow_tasks(
        status: Optional[str] = typer.Option(None, "--status", "-s", help="Filter by status"),
        project_id: Optional[str] = typer.Option(None, "--project", help="Filter by project"),
    ):
        """List scheduled tasks."""
        from brain.projects.store import ProjectStore

        settings = _ensure_initialized()
        store = ProjectStore(settings.paths.db_path)
        rows = store.list_tasks(status=status, project_id=project_id)
        if not rows:
            console.print("[dim]No scheduled tasks found.[/dim]")
            return
        table = Table(title="Scheduled Tasks")
        table.add_column("ID", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Status", style="green")
        table.add_column("Priority", style="magenta")
        table.add_column("Due", style="dim")
        for row in rows:
            table.add_row(
                row["task_id"],
                row["title"],
                row["status"],
                row["priority"],
                row.get("due_date") or "",
            )
        console.print(table)

    @automations_app.command("list")
    def workflow_automations_list(
        status: Optional[str] = typer.Option(None, "--status", help="Filter by active|paused"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List recurring workflow-native automations."""
        store = _automation_store()
        rows = [row.to_dict() for row in store.list(status=status)]
        if json_out:
            typer.echo(json.dumps({"count": len(rows), "automations": rows}, indent=2))
            return
        if not rows:
            console.print("[dim]No workflow automations configured.[/dim]")
            return
        table = Table(title=f"Workflow Automations ({len(rows)})")
        table.add_column("ID", style="cyan")
        table.add_column("Name", style="white")
        table.add_column("Status", style="green")
        table.add_column("Schedule", style="magenta")
        table.add_column("Next Run", style="dim")
        for row in rows:
            table.add_row(
                str(row["automation_id"]),
                str(row["name"]),
                str(row["status"]),
                str(row["schedule"]),
                str(row.get("next_run_at") or ""),
            )
        console.print(table)

    @automations_app.command("show")
    def workflow_automations_show(
        automation_id: str = typer.Argument(..., help="Workflow automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one recurring automation definition."""
        store = _automation_store()
        row = store.get(automation_id)
        if row is None:
            console.print(f"[red]Unknown workflow automation:[/red] {automation_id}")
            raise typer.Exit(1)
        payload = row.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[bold]{row.name}[/bold] ({row.automation_id})")
        console.print(f"Status: {row.status}")
        console.print(f"Schedule: {row.schedule}")
        console.print(f"Priority: {row.task_priority}")
        if row.project_id:
            console.print(f"Project: {row.project_id}")
        if row.next_run_at:
            console.print(f"Next run: {row.next_run_at}")
        if row.last_run_at:
            console.print(f"Last run: {row.last_run_at}")
        console.print(f"Prompt: {row.prompt}")

    @automations_app.command("create")
    def workflow_automations_create(
        name: str = typer.Argument(..., help="Automation name"),
        prompt: str = typer.Option(..., "--prompt", help="Prompt or task text to materialize"),
        schedule: str = typer.Option(
            ..., "--schedule", help="Schedule: interval:<seconds> or cron:<5-field>"
        ),
        task_priority: str = typer.Option(
            "medium", "--priority", help="Task priority: low|medium|high|critical"
        ),
        project_id: Optional[str] = typer.Option(None, "--project", help="Associated project ID"),
        paused: bool = typer.Option(False, "--paused", help="Create in paused state"),
        generate_invoke_token: bool = typer.Option(
            False,
            "--generate-invoke-token",
            help="Create a per-automation token for POST .../run (shown once; also rotatable via API/CLI).",  # noqa: E501
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a recurring automation that materializes scheduled tasks."""
        store = _automation_store()
        try:
            row, plain = store.create(
                name=name,
                prompt=prompt,
                schedule=schedule,
                status="paused" if paused else "active",
                task_priority=task_priority,
                project_id=project_id,
                generate_invoke_token=generate_invoke_token,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        payload = row.to_dict()
        if plain:
            payload["invoke_token"] = plain
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Created workflow automation:[/green] {row.automation_id}")
        if plain:
            console.print(
                "[yellow]Invoke token (save securely; shown once):[/yellow]\n"
                f"{plain}\n"
                "[dim]Use header X-SB-Automation-Invoke on POST /workflow-automations/{id}/run[/dim]"  # noqa: E501
            )

    @automations_app.command("run")
    def workflow_automations_run(
        automation_id: Optional[str] = typer.Argument(
            None, help="Workflow automation id. Omit with --due-only."
        ),
        due_only: bool = typer.Option(False, "--due-only", help="Run all due automations."),
        as_of: Optional[str] = typer.Option(None, "--as-of", help="Override current timestamp."),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without creating tasks."),
        limit: int = typer.Option(20, "--limit", help="Maximum due automations to run."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run one automation now or materialize all currently due automations."""
        if due_only and automation_id:
            console.print("[red]Provide either <automation_id> or --due-only, not both.[/red]")
            raise typer.Exit(1)
        if not due_only and not automation_id:
            console.print("[red]Missing workflow automation id or --due-only.[/red]")
            raise typer.Exit(1)
        store = _automation_store()
        project_store = _project_store()
        try:
            if due_only:
                if dry_run:
                    payload = {
                        "count": 0,
                        "due_only": True,
                        "runs": [
                            store.preview_run(row.automation_id, as_of=as_of)
                            for row in store.due(as_of=as_of, limit=limit)
                        ],
                    }
                    payload["count"] = len(payload["runs"])
                else:
                    payload = store.run_due(project_store=project_store, as_of=as_of, limit=limit)
            elif dry_run:
                payload = store.preview_run(str(automation_id), as_of=as_of)
            else:
                payload = store.run(str(automation_id), project_store=project_store, as_of=as_of)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if due_only:
            console.print(f"[green]Workflow automations run:[/green] {payload.get('count', 0)}")
            return
        task = payload.get("task") if isinstance(payload, dict) else None
        task_id = task.get("task_id") if isinstance(task, dict) else None
        if dry_run:
            console.print("[green]Workflow automation preview ready.[/green]")
            return
        console.print(
            f"[green]Workflow automation ran:[/green] {automation_id} -> task {task_id or '?'}"
        )

    @automations_app.command("pause")
    def workflow_automations_pause(
        automation_id: str = typer.Argument(..., help="Workflow automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Pause one automation."""
        _set_workflow_automation_status(automation_id, "paused", json_out=json_out)

    @automations_app.command("resume")
    def workflow_automations_resume(
        automation_id: str = typer.Argument(..., help="Workflow automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Resume one automation."""
        _set_workflow_automation_status(automation_id, "active", json_out=json_out)

    @automations_app.command("delete")
    def workflow_automations_delete(
        automation_id: str = typer.Argument(..., help="Workflow automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Delete one recurring automation definition."""
        store = _automation_store()
        try:
            payload = store.delete(automation_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[yellow]Deleted workflow automation:[/yellow] {automation_id}")

    @automations_app.command("rotate-invoke-token")
    def workflow_automations_rotate_invoke_token(
        automation_id: str = typer.Argument(..., help="Workflow automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Rotate the per-automation invoke token used for narrow API access to run."""
        store = _automation_store()
        try:
            row, plain = store.rotate_invoke_token(automation_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        payload = {**row.to_dict(), "invoke_token": plain}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Rotated invoke token for[/green] {automation_id}")
        console.print(f"[yellow]{plain}[/yellow]")

    @automations_app.command("clear-invoke-token")
    def workflow_automations_clear_invoke_token(
        automation_id: str = typer.Argument(..., help="Workflow automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Remove per-automation invoke token (only global serve auth can run the automation)."""
        store = _automation_store()
        try:
            row = store.clear_invoke_token(automation_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(row.to_dict(), indent=2))
            return
        console.print(f"[green]Cleared invoke token for[/green] {automation_id}")


def _parse_input_pairs(values: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for raw in values:
        if "=" not in raw:
            raise typer.BadParameter(f"Invalid --input '{raw}'. Expected key=value")
        key, value = raw.split("=", 1)
        key = key.strip()
        if not key:
            raise typer.BadParameter(f"Invalid --input '{raw}'. Empty key")
        text = value.strip()
        parsed: Any = text
        if text:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = text
        out[key] = parsed
    return out


def _get_registry() -> WorkflowRegistry:
    settings = _ensure_initialized()
    return WorkflowRegistry(settings=settings, db_path=settings.paths.db_path)


def _project_store():
    from brain.projects.store import ProjectStore

    settings = _ensure_initialized()
    return ProjectStore(settings.paths.db_path)


def _automation_store() -> WorkflowAutomationStore:
    settings = _ensure_initialized()
    return WorkflowAutomationStore(settings.paths.state_dir)


def _set_workflow_automation_status(
    automation_id: str,
    status: str,
    *,
    json_out: bool,
) -> None:
    store = _automation_store()
    try:
        row = store.set_status(automation_id, status)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    if json_out:
        typer.echo(json.dumps(row.to_dict(), indent=2))
        return
    console.print(f"[green]{status.title()} workflow automation:[/green] {automation_id}")


def _build_runner(settings) -> WorkflowRunner:
    event_log = get_event_log()
    retriever = get_retriever()
    web_search = ADKSearchClient(
        model="gemini-2.0-flash",
        state_dir=settings.paths.state_dir,
    )
    tools = AgentToolRegistry(
        settings=settings,
        retriever=retriever,
        event_log=event_log,
        vector_store=get_vector_store(),
        file_hash_store=get_file_hash_store(),
        web_search_client=web_search,
        permission_mode=PermissionMode.ASK,
    )
    return WorkflowRunner(
        settings=settings,
        event_log=event_log,
        tools=tools,
        db_path=settings.paths.db_path,
    )


__all__ = ["register"]
