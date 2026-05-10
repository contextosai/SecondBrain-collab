"""Shared helpers for Microsoft Teams CLI commands."""

from __future__ import annotations

import json
from typing import Any

import typer

from brain.cli._factory import console


DEVICE_LOGIN_HINT = "set TEAMS_GRAPH_CLIENT_ID, then run `sb teams device-login`"


def emit_preview(payload: dict[str, Any], json_out: bool) -> None:
    if json_out:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
        return
    console.print("[yellow]Dry run only; no Microsoft Graph write was made.[/yellow]")
    console.print_json(json.dumps(payload, ensure_ascii=True))


def parse_mentions(raw_mentions: list[str] | None) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for raw in raw_mentions or []:
        value = str(raw or "").strip()
        if not value:
            continue
        if "=" not in value:
            raise typer.BadParameter("Mention must be USER_ID=Display Name.")
        user_id, display_name = value.split("=", 1)
        rows.append({"user_id": user_id.strip(), "display_name": display_name.strip()})
    return rows


def parse_json_objects(raw_items: list[str] | None, *, label: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in raw_items or []:
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise typer.BadParameter(f"{label} must be JSON object text: {exc}") from exc
        if not isinstance(item, dict):
            raise typer.BadParameter(f"{label} must decode to a JSON object.")
        rows.append(item)
    return rows


def parse_json_object(raw: str | None, *, label: str) -> dict[str, Any] | None:
    if raw is None or raw == "":
        return None
    try:
        item = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"{label} must be JSON object text: {exc}") from exc
    if not isinstance(item, dict):
        raise typer.BadParameter(f"{label} must decode to a JSON object.")
    return item


def graph_error_message(payload: dict[str, Any]) -> str:
    status = _status_code(payload)
    if status < 400:
        return ""
    body_message = _graph_body_message(payload)
    if status == 403:
        details = [
            "Microsoft Graph returned 403 Forbidden.",
            (
                "The Azure CLI account is signed in, but the Graph token is not authorized "
                "for this Teams operation."
            ),
            (
                "Changing Azure subscriptions will not add Microsoft Graph Teams scopes; "
                "Azure CLI cannot request the required Teams scopes for its first-party app."
            ),
            f"Use the device-code path instead: {DEVICE_LOGIN_HINT}.",
            (
                "The Entra app must be a public-client app with delegated Microsoft Graph "
                "permissions such as User.Read, Chat.ReadBasic or Chat.ReadWrite."
            ),
        ]
        if body_message:
            details.append(f"Graph detail: {body_message}")
        return "\n".join(details)
    if status == 401:
        details = [
            "Microsoft Graph returned 401 Unauthorized.",
            "Run `az login`, `sb teams device-login`, or `sb teams auth` and retry.",
        ]
        if body_message:
            details.append(f"Graph detail: {body_message}")
        return "\n".join(details)
    fallback = str(payload.get("error") or body_message or f"Microsoft Graph returned {status}.")
    return fallback


def message_preview(
    action: str,
    *,
    content_type: str = "text",
    mentions: list[dict[str, str]] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    from brain.connectors.teams_helpers import message_body

    message = str(kwargs.pop("message", "")).strip()
    if not message:
        console.print("[red]Teams message text must not be empty.[/red]")
        raise typer.Exit(1)
    return {
        "dry_run": True,
        "action": action,
        "target": kwargs,
        "request_body": message_body(
            message,
            content_type=content_type,
            mentions=mentions,
            attachments=attachments,
        ),
    }


def _status_code(payload: dict[str, Any]) -> int:
    try:
        return int(payload.get("status_code") or 0)
    except (TypeError, ValueError):
        return 0


def _graph_body_message(payload: dict[str, Any]) -> str:
    parsed = payload.get("json")
    if not isinstance(parsed, dict):
        body = str(payload.get("body") or "").strip()
        if body:
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                return body[:500]
    if not isinstance(parsed, dict):
        return ""
    error = parsed.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "").strip()
    return str(parsed.get("message") or "").strip()


def planner_create_preview(
    *,
    plan_id: str,
    bucket_id: str,
    title: str,
    due_date_time: str = "",
    start_date_time: str = "",
    assignee_user_ids: list[str] | None = None,
) -> dict[str, Any]:
    from brain.connectors.teams_helpers import planner_task_body

    try:
        body = planner_task_body(
            plan_id=plan_id,
            bucket_id=bucket_id,
            title=title,
            due_date_time=due_date_time,
            start_date_time=start_date_time,
            assignee_user_ids=assignee_user_ids,
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    return {"dry_run": True, "action": "create_planner_task", "request_body": body}


def planner_update_preview(
    *,
    task_id: str,
    etag: str = "",
    title: str | None = None,
    bucket_id: str | None = None,
    due_date_time: str | None = None,
    start_date_time: str | None = None,
    percent_complete: int | None = None,
    priority: int | None = None,
    assignee_user_ids: list[str] | None = None,
) -> dict[str, Any]:
    from brain.connectors.teams_helpers import planner_task_update_body

    try:
        body = planner_task_update_body(
            title=title,
            bucket_id=bucket_id,
            due_date_time=due_date_time,
            start_date_time=start_date_time,
            percent_complete=percent_complete,
            priority=priority,
            assignee_user_ids=assignee_user_ids,
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    return {
        "dry_run": True,
        "action": "update_planner_task",
        "target": {"task_id": task_id},
        "etag": etag or "<fetch-before-write>",
        "request_body": body,
    }


def planner_delete_preview(*, task_id: str, etag: str = "") -> dict[str, Any]:
    return {
        "dry_run": True,
        "action": "delete_planner_task",
        "target": {"task_id": task_id},
        "etag": etag or "<fetch-before-write>",
    }


def planner_details_update_preview(
    *,
    task_id: str,
    etag: str = "",
    description: str | None = None,
    preview_type: str | None = None,
    checklist_items: list[str] | None = None,
    checklist: dict[str, Any] | None = None,
    references: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from brain.connectors.teams_helpers import planner_task_details_update_body

    try:
        body = planner_task_details_update_body(
            description=description,
            preview_type=preview_type,
            checklist_items=checklist_items,
            checklist=checklist,
            references=references,
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    return {
        "dry_run": True,
        "action": "update_planner_task_details",
        "target": {"task_id": task_id},
        "etag": etag or "<fetch-before-write>",
        "request_body": body,
    }
