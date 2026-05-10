"""Shared helpers for Microsoft Graph Teams connector requests."""

from __future__ import annotations

import html
from typing import Any
from urllib import parse as urlparse


def with_auth_header(headers: dict[str, str] | None, token: str) -> dict[str, str]:
    merged = dict(headers or {})
    if not any(key.lower() == "authorization" for key in merged):
        merged["Authorization"] = f"Bearer {token}"
    return merged


def bounded_limit(value: int, default: int = 20, maximum: int = 100) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(1, min(parsed, maximum))


def quote_id(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError("Teams identifier must not be empty.")
    return urlparse.quote(cleaned, safe="")


def message_body(
    text: str,
    *,
    content_type: str = "text",
    mentions: list[dict[str, str]] | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    content = str(text or "").strip()
    if not content:
        raise ValueError("Teams message text must not be empty.")
    normalized_content_type = str(content_type or "text").strip().lower()
    if normalized_content_type not in {"text", "html"}:
        raise ValueError("Teams message content type must be text or html.")
    body_content = content
    mention_rows = message_mentions(mentions)
    if mention_rows:
        normalized_content_type = "html"
        mention_prefix = " ".join(
            f'<at id="{row["id"]}">{html.escape(str(row["mentionText"]))}</at>'
            for row in mention_rows
        )
        body_content = f"{mention_prefix} {content}"
    body: dict[str, Any] = {
        "body": {"contentType": normalized_content_type, "content": body_content}
    }
    if mention_rows:
        body["mentions"] = mention_rows
    clean_attachments = [item for item in attachments or [] if isinstance(item, dict)]
    if clean_attachments:
        body["attachments"] = clean_attachments
    return body


def message_mentions(mentions: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(mentions or []):
        user_id = str(item.get("user_id") or item.get("id") or "").strip()
        display_name = str(item.get("display_name") or item.get("name") or "").strip()
        if not user_id or not display_name:
            continue
        rows.append(
            {
                "id": index,
                "mentionText": display_name,
                "mentioned": {
                    "user": {
                        "id": user_id,
                        "displayName": display_name,
                        "userIdentityType": "aadUser",
                    }
                },
            }
        )
    return rows


def planner_task_body(
    *,
    plan_id: str,
    bucket_id: str,
    title: str,
    due_date_time: str = "",
    start_date_time: str = "",
    assignee_user_ids: list[str] | None = None,
) -> dict[str, Any]:
    clean_plan_id = str(plan_id or "").strip()
    clean_bucket_id = str(bucket_id or "").strip()
    clean_title = str(title or "").strip()
    if not clean_plan_id:
        raise ValueError("Planner plan ID must not be empty.")
    if not clean_bucket_id:
        raise ValueError("Planner bucket ID must not be empty.")
    if not clean_title:
        raise ValueError("Planner task title must not be empty.")

    body: dict[str, Any] = {
        "planId": clean_plan_id,
        "bucketId": clean_bucket_id,
        "title": clean_title,
    }
    if due_date_time:
        body["dueDateTime"] = str(due_date_time).strip()
    if start_date_time:
        body["startDateTime"] = str(start_date_time).strip()

    assignments = planner_assignments(assignee_user_ids)
    if assignments:
        body["assignments"] = assignments
    return body


def planner_task_update_body(
    *,
    title: str | None = None,
    bucket_id: str | None = None,
    due_date_time: str | None = None,
    start_date_time: str | None = None,
    percent_complete: int | None = None,
    priority: int | None = None,
    assignee_user_ids: list[str] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {}
    set_if_present(body, "title", title)
    set_if_present(body, "bucketId", bucket_id)
    set_if_present(body, "dueDateTime", due_date_time)
    set_if_present(body, "startDateTime", start_date_time)
    if percent_complete is not None:
        body["percentComplete"] = bounded_int(percent_complete, minimum=0, maximum=100)
    if priority is not None:
        body["priority"] = bounded_int(priority, minimum=0, maximum=10)
    if assignee_user_ids is not None:
        body["assignments"] = planner_assignments(assignee_user_ids)
    if not body:
        raise ValueError("Planner task update must include at least one field.")
    return body


def planner_task_details_update_body(
    *,
    description: str | None = None,
    preview_type: str | None = None,
    checklist_items: list[str] | None = None,
    checklist: dict[str, Any] | None = None,
    references: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {}
    set_if_present(body, "description", description)
    set_if_present(body, "previewType", preview_type)
    if checklist is not None:
        body["checklist"] = checklist
    elif checklist_items is not None:
        body["checklist"] = checklist_from_titles(checklist_items)
    if references is not None:
        body["references"] = references
    if not body:
        raise ValueError("Planner task details update must include at least one field.")
    return body


def checklist_from_titles(items: list[str]) -> dict[str, Any]:
    from uuid import uuid4

    checklist: dict[str, Any] = {}
    for title in items:
        clean_title = str(title or "").strip()
        if not clean_title:
            continue
        checklist[str(uuid4())] = {
            "@odata.type": "#microsoft.graph.plannerChecklistItem",
            "title": clean_title,
            "isChecked": False,
        }
    return checklist


def planner_assignments(assignee_user_ids: list[str] | None) -> dict[str, Any]:
    return {
        str(user_id).strip(): {
            "@odata.type": "#microsoft.graph.plannerAssignment",
            "orderHint": " !",
        }
        for user_id in assignee_user_ids or []
        if str(user_id).strip()
    }


def set_if_present(body: dict[str, Any], key: str, value: str | None) -> None:
    if value is not None:
        body[key] = str(value).strip()


def bounded_int(value: int, *, minimum: int, maximum: int) -> int:
    parsed = int(value)
    return max(minimum, min(parsed, maximum))


def extract_etag(payload: dict[str, Any]) -> str:
    parsed = payload.get("json")
    if isinstance(parsed, dict):
        value = str(parsed.get("@odata.etag") or "").strip()
        if value:
            return value
    headers = payload.get("headers")
    if isinstance(headers, dict):
        for key, value in headers.items():
            if str(key).lower() == "etag":
                return str(value or "").strip()
    return ""


def user_filter(query: str) -> str:
    quoted = odata_string(query)
    return (
        f"startswith(displayName,{quoted}) or "
        f"startswith(mail,{quoted}) or "
        f"startswith(userPrincipalName,{quoted})"
    )


def filter_graph_collection(
    payload: dict[str, Any],
    *,
    query: str,
    keys: tuple[str, ...],
) -> dict[str, Any]:
    parsed = payload.get("json")
    if not isinstance(parsed, dict):
        return payload
    needle = str(query or "").strip().casefold()
    if not needle:
        raise ValueError("Resolve query must not be empty.")
    values = parsed.get("value")
    if not isinstance(values, list):
        return payload
    filtered = [
        item
        for item in values
        if isinstance(item, dict)
        and any(needle in str(item.get(key) or "").casefold() for key in keys)
    ]
    return {**payload, "json": {**parsed, "value": filtered, "resolved_count": len(filtered)}}


def odata_string(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError("OData filter value must not be empty.")
    return "'" + cleaned.replace("'", "''") + "'"
