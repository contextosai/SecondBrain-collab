"""Planner ToolSpecs for the Microsoft Teams integration."""

from __future__ import annotations

from typing import Any, Callable

from brain.connectors.teams import TeamsConnector
from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec

LoggedFn = Callable[[str, Any], Any]


def planner_tool_specs(
    connector: TeamsConnector,
    logged: LoggedFn,
    common: dict[str, Any],
    metadata: Callable[[str], dict[str, Any]],
) -> list[tuple[ToolSpec, Any]]:
    return [
        (
            ToolSpec(
                tool_id="teams.planner.plans.list",
                name="List Planner Plans",
                description="List Planner plans owned by one Microsoft 365 group or team.",
                safety_class=SafetyClass.NETWORK,
                idempotent=True,
                args_schema=[
                    ToolArgSchema(
                        name="group_id",
                        type="string",
                        required=True,
                        description="Microsoft 365 group or Teams team ID.",
                    )
                ],
                metadata=metadata("network_read"),
                **common,
            ),
            logged(
                "teams.planner.plans.list",
                lambda group_id, **_: connector.list_planner_plans(group_id=group_id),
            ),
        ),
        (
            ToolSpec(
                tool_id="teams.planner.buckets.list",
                name="List Planner Buckets",
                description="List Planner buckets for one plan.",
                safety_class=SafetyClass.NETWORK,
                idempotent=True,
                args_schema=[
                    ToolArgSchema(
                        name="plan_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner plan ID.",
                    )
                ],
                metadata=metadata("network_read"),
                **common,
            ),
            logged(
                "teams.planner.buckets.list",
                lambda plan_id, **_: connector.list_planner_buckets(plan_id=plan_id),
            ),
        ),
        (
            ToolSpec(
                tool_id="teams.planner.tasks.list",
                name="List Planner Tasks",
                description="List Planner tasks for one plan.",
                safety_class=SafetyClass.NETWORK,
                idempotent=True,
                args_schema=[
                    ToolArgSchema(
                        name="plan_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner plan ID.",
                    )
                ],
                metadata=metadata("network_read"),
                **common,
            ),
            logged(
                "teams.planner.tasks.list",
                lambda plan_id, **_: connector.list_planner_tasks(plan_id=plan_id),
            ),
        ),
        (
            ToolSpec(
                tool_id="teams.planner.task.get",
                name="Get Planner Task",
                description="Fetch one Microsoft Planner task by ID.",
                safety_class=SafetyClass.NETWORK,
                idempotent=True,
                args_schema=[
                    ToolArgSchema(
                        name="task_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner task ID.",
                    )
                ],
                metadata=metadata("network_read"),
                **common,
            ),
            logged(
                "teams.planner.task.get",
                lambda task_id, **_: connector.get_planner_task(task_id=task_id),
            ),
        ),
        (
            ToolSpec(
                tool_id="teams.planner.task.details.get",
                name="Get Planner Task Details",
                description="Fetch one Microsoft Planner task details object.",
                safety_class=SafetyClass.NETWORK,
                idempotent=True,
                args_schema=[
                    ToolArgSchema(
                        name="task_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner task ID.",
                    )
                ],
                metadata=metadata("network_read"),
                **common,
            ),
            logged(
                "teams.planner.task.details.get",
                lambda task_id, **_: connector.get_planner_task_details(task_id=task_id),
            ),
        ),
        (
            ToolSpec(
                tool_id="teams.planner.task.create",
                name="Create Planner Task",
                description="Create a task in one Microsoft Planner plan bucket.",
                safety_class=SafetyClass.DESTRUCTIVE,
                idempotent=False,
                args_schema=[
                    ToolArgSchema(
                        name="plan_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner plan ID.",
                    ),
                    ToolArgSchema(
                        name="bucket_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner bucket ID.",
                    ),
                    ToolArgSchema(
                        name="title",
                        type="string",
                        required=True,
                        description="Planner task title.",
                    ),
                    ToolArgSchema(
                        name="due_date_time",
                        type="string",
                        required=False,
                        description="Optional ISO 8601 due timestamp.",
                        default="",
                    ),
                    ToolArgSchema(
                        name="start_date_time",
                        type="string",
                        required=False,
                        description="Optional ISO 8601 start timestamp.",
                        default="",
                    ),
                    ToolArgSchema(
                        name="assignee_user_ids",
                        type="array",
                        required=False,
                        description="Optional Microsoft Entra user IDs to assign.",
                        default=[],
                    ),
                ],
                requires_permission=["teams.planner.write"],
                metadata=metadata("external_write"),
                **common,
            ),
            logged(
                "teams.planner.task.create",
                lambda plan_id,
                bucket_id,
                title,
                due_date_time="",
                start_date_time="",
                assignee_user_ids=None,
                **_: (  # noqa: E501
                    connector.create_planner_task(
                        plan_id=plan_id,
                        bucket_id=bucket_id,
                        title=title,
                        due_date_time=due_date_time,
                        start_date_time=start_date_time,
                        assignee_user_ids=assignee_user_ids,
                    )
                ),
            ),
        ),
        (
            ToolSpec(
                tool_id="teams.planner.task.update",
                name="Update Planner Task",
                description="Update a Microsoft Planner task using an ETag-safe write.",
                safety_class=SafetyClass.DESTRUCTIVE,
                idempotent=False,
                args_schema=[
                    ToolArgSchema(
                        name="task_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner task ID.",
                    ),
                    ToolArgSchema(
                        name="etag",
                        type="string",
                        required=False,
                        description="Optional Planner task ETag. Fetched first when omitted.",
                        default="",
                    ),
                    ToolArgSchema(
                        name="title",
                        type="string",
                        required=False,
                        description="New task title.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="bucket_id",
                        type="string",
                        required=False,
                        description="New bucket ID.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="due_date_time",
                        type="string",
                        required=False,
                        description="New ISO 8601 due timestamp.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="start_date_time",
                        type="string",
                        required=False,
                        description="New ISO 8601 start timestamp.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="percent_complete",
                        type="integer",
                        required=False,
                        description="New percent complete, 0-100.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="priority",
                        type="integer",
                        required=False,
                        description="New Planner priority.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="assignee_user_ids",
                        type="array",
                        required=False,
                        description="Optional replacement assignee user IDs.",
                        default=None,
                    ),
                ],
                requires_permission=["teams.planner.write"],
                metadata=metadata("external_write"),
                **common,
            ),
            logged(
                "teams.planner.task.update",
                lambda task_id,
                etag="",
                title=None,
                bucket_id=None,
                due_date_time=None,
                start_date_time=None,
                percent_complete=None,
                priority=None,
                assignee_user_ids=None,
                **_: (  # noqa: E501
                    connector.update_planner_task(
                        task_id=task_id,
                        etag=etag,
                        title=title,
                        bucket_id=bucket_id,
                        due_date_time=due_date_time,
                        start_date_time=start_date_time,
                        percent_complete=percent_complete,
                        priority=priority,
                        assignee_user_ids=assignee_user_ids,
                    )
                ),
            ),
        ),
        (
            ToolSpec(
                tool_id="teams.planner.task.delete",
                name="Delete Planner Task",
                description="Delete a Microsoft Planner task using an ETag-safe write.",
                safety_class=SafetyClass.DESTRUCTIVE,
                idempotent=False,
                args_schema=[
                    ToolArgSchema(
                        name="task_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner task ID.",
                    ),
                    ToolArgSchema(
                        name="etag",
                        type="string",
                        required=False,
                        description="Optional Planner task ETag. Fetched first when omitted.",
                        default="",
                    ),
                ],
                requires_permission=["teams.planner.write"],
                metadata=metadata("external_write"),
                **common,
            ),
            logged(
                "teams.planner.task.delete",
                lambda task_id, etag="", **_: connector.delete_planner_task(
                    task_id=task_id,
                    etag=etag,
                ),
            ),
        ),
        (
            ToolSpec(
                tool_id="teams.planner.task.details.update",
                name="Update Planner Task Details",
                description="Update Planner task details using an ETag-safe write.",
                safety_class=SafetyClass.DESTRUCTIVE,
                idempotent=False,
                args_schema=[
                    ToolArgSchema(
                        name="task_id",
                        type="string",
                        required=True,
                        description="Microsoft Planner task ID.",
                    ),
                    ToolArgSchema(
                        name="etag",
                        type="string",
                        required=False,
                        description="Optional Planner task details ETag. Fetched first when omitted.",  # noqa: E501
                        default="",
                    ),
                    ToolArgSchema(
                        name="description",
                        type="string",
                        required=False,
                        description="New task description.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="preview_type",
                        type="string",
                        required=False,
                        description="New Planner preview type.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="checklist_items",
                        type="array",
                        required=False,
                        description="Optional checklist item titles to add.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="checklist",
                        type="object",
                        required=False,
                        description="Planner checklist object patch.",
                        default=None,
                    ),
                    ToolArgSchema(
                        name="references",
                        type="object",
                        required=False,
                        description="Planner references object patch.",
                        default=None,
                    ),
                ],
                requires_permission=["teams.planner.write"],
                metadata=metadata("external_write"),
                **common,
            ),
            logged(
                "teams.planner.task.details.update",
                lambda task_id,
                etag="",
                description=None,
                preview_type=None,
                checklist_items=None,
                checklist=None,
                references=None,
                **_: (  # noqa: E501
                    connector.update_planner_task_details(
                        task_id=task_id,
                        etag=etag,
                        description=description,
                        preview_type=preview_type,
                        checklist_items=checklist_items,
                        checklist=checklist,
                        references=references,
                    )
                ),
            ),
        ),
    ]
