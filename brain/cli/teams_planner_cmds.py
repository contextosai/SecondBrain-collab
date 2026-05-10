"""Microsoft Planner commands for the Teams CLI."""

from __future__ import annotations

from typing import Any, Callable

import typer

from brain.cli.teams_support import (
    emit_preview,
    planner_create_preview,
    planner_delete_preview,
    planner_update_preview,
)


def register_planner_commands(
    teams_app: typer.Typer,
    *,
    connector_factory: Callable[[], Any],
    call: Callable[[Callable[[], Any]], Any],
    emit_payload: Callable[[dict, bool], None],
    require_force: Callable[[bool], None],
) -> None:
    @teams_app.command("planner-plans")
    def planner_plans(
        group_id: str = typer.Argument(..., help="Microsoft 365 group or Teams team ID."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List Planner plans owned by one Microsoft 365 group or team."""
        connector = connector_factory()
        payload = call(lambda: connector.list_planner_plans(group_id))
        emit_payload(payload, json_out)

    @teams_app.command("planner-buckets")
    def planner_buckets(
        plan_id: str = typer.Argument(..., help="Microsoft Planner plan ID."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List Planner buckets for one plan."""
        connector = connector_factory()
        payload = call(lambda: connector.list_planner_buckets(plan_id))
        emit_payload(payload, json_out)

    @teams_app.command("planner-tasks")
    def planner_tasks(
        plan_id: str = typer.Argument(..., help="Microsoft Planner plan ID."),
        all_pages: bool = typer.Option(False, "--all-pages", help="Follow Graph nextLink pages."),
        max_pages: int = typer.Option(5, "--max-pages", min=1, max=25),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List Planner tasks for one plan."""
        connector = connector_factory()
        payload = call(
            lambda: connector.list_planner_tasks(
                plan_id,
                all_pages=all_pages,
                max_pages=max_pages,
            )
        )
        emit_payload(payload, json_out)

    @teams_app.command("planner-task")
    def planner_task(
        task_id: str = typer.Argument(..., help="Microsoft Planner task ID."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Fetch one Microsoft Planner task by ID."""
        connector = connector_factory()
        payload = call(lambda: connector.get_planner_task(task_id))
        emit_payload(payload, json_out)

    @teams_app.command("create-planner-task")
    def create_planner_task(
        plan_id: str = typer.Argument(..., help="Microsoft Planner plan ID."),
        bucket_id: str = typer.Argument(..., help="Microsoft Planner bucket ID."),
        title: str = typer.Argument(..., help="Planner task title."),
        due_date_time: str = typer.Option("", "--due-date-time", help="ISO 8601 due timestamp."),
        start_date_time: str = typer.Option(
            "",
            "--start-date-time",
            help="ISO 8601 start timestamp.",
        ),
        assignee_user_ids: list[str] | None = typer.Option(
            None,
            "--assign",
            help="Microsoft Entra user ID to assign. Repeat for multiple assignees.",
        ),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without creating a task."),
        force: bool = typer.Option(False, "--force", help="Confirm this external write."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Create a task in one Microsoft Planner bucket."""
        if dry_run:
            emit_preview(
                planner_create_preview(
                    plan_id=plan_id,
                    bucket_id=bucket_id,
                    title=title,
                    due_date_time=due_date_time,
                    start_date_time=start_date_time,
                    assignee_user_ids=assignee_user_ids,
                ),
                json_out,
            )
            return
        require_force(force)
        connector = connector_factory()
        payload = call(
            lambda: connector.create_planner_task(
                plan_id=plan_id,
                bucket_id=bucket_id,
                title=title,
                due_date_time=due_date_time,
                start_date_time=start_date_time,
                assignee_user_ids=assignee_user_ids,
            )
        )
        emit_payload(payload, json_out)

    @teams_app.command("update-planner-task")
    def update_planner_task(
        task_id: str = typer.Argument(..., help="Microsoft Planner task ID."),
        etag: str = typer.Option("", "--etag", help="Planner task ETag. Fetched when omitted."),
        title: str | None = typer.Option(None, "--title", help="New task title."),
        bucket_id: str | None = typer.Option(None, "--bucket-id", help="New bucket ID."),
        due_date_time: str | None = typer.Option(
            None, "--due-date-time", help="New due timestamp."
        ),
        start_date_time: str | None = typer.Option(None, "--start-date-time"),
        percent_complete: int | None = typer.Option(None, "--percent-complete", min=0, max=100),
        priority: int | None = typer.Option(None, "--priority", min=0, max=10),
        assignee_user_ids: list[str] | None = typer.Option(None, "--assign"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without updating."),
        force: bool = typer.Option(False, "--force", help="Confirm this external write."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Update a Microsoft Planner task using an ETag-safe write."""
        if dry_run:
            emit_preview(
                planner_update_preview(
                    task_id=task_id,
                    etag=etag,
                    title=title,
                    bucket_id=bucket_id,
                    due_date_time=due_date_time,
                    start_date_time=start_date_time,
                    percent_complete=percent_complete,
                    priority=priority,
                    assignee_user_ids=assignee_user_ids,
                ),
                json_out,
            )
            return
        require_force(force)
        connector = connector_factory()
        payload = call(
            lambda: connector.update_planner_task(
                task_id,
                etag=etag,
                title=title,
                bucket_id=bucket_id,
                due_date_time=due_date_time,
                start_date_time=start_date_time,
                percent_complete=percent_complete,
                priority=priority,
                assignee_user_ids=assignee_user_ids,
            )
        )
        emit_payload(payload, json_out)

    @teams_app.command("delete-planner-task")
    def delete_planner_task(
        task_id: str = typer.Argument(..., help="Microsoft Planner task ID."),
        etag: str = typer.Option("", "--etag", help="Planner task ETag. Fetched when omitted."),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without deleting."),
        force: bool = typer.Option(False, "--force", help="Confirm this external write."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Delete a Microsoft Planner task using an ETag-safe write."""
        if dry_run:
            emit_preview(planner_delete_preview(task_id=task_id, etag=etag), json_out)
            return
        require_force(force)
        connector = connector_factory()
        payload = call(lambda: connector.delete_planner_task(task_id, etag=etag))
        emit_payload(payload, json_out)
