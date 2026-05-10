"""Stdio MCP server that wraps NativeAppleDataProvider.

Run as:  python -m brain.apple.mcp_server

Reads a single JSON-RPC request from stdin, dispatches to the native
Apple provider, and prints a JSON-RPC response to stdout.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from typing import Any

from brain.apple.providers.native import NativeAppleDataProvider
from brain.mcp.protocol import jsonrpc_error, jsonrpc_success


# ---------------------------------------------------------------------------
# Tool definitions exposed via tools/list
# ---------------------------------------------------------------------------

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "list_mailboxes",
        "title": "List Mailboxes",
        "description": "List mailboxes in Apple Mail, optionally filtered by account.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account": {"type": ["string", "null"], "description": "Account name filter"},
            },
        },
    },
    {
        "name": "search_mail",
        "title": "Search Mail",
        "description": "Full-text search Apple Mail messages.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "account": {"type": ["string", "null"]},
                "mailbox": {"type": ["string", "null"]},
                "unread_only": {"type": ["boolean", "null"]},
                "flagged_only": {"type": ["boolean", "null"]},
                "sender": {"type": ["string", "null"]},
                "subject": {"type": ["string", "null"]},
                "date_from": {"type": ["string", "null"], "description": "ISO datetime"},
                "date_to": {"type": ["string", "null"], "description": "ISO datetime"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "get_message",
        "title": "Get Message",
        "description": "Retrieve a single mail message by ID or stable reference.",
        "inputSchema": {
            "type": "object",
            "required": ["identifier"],
            "properties": {
                "identifier": {"type": "string"},
            },
        },
    },
    {
        "name": "list_upcoming_events",
        "title": "List Upcoming Events",
        "description": "List calendar events in a date range.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "start": {"type": ["string", "null"], "description": "ISO datetime"},
                "end": {"type": ["string", "null"], "description": "ISO datetime"},
                "calendar_names": {"type": "array", "items": {"type": "string"}, "default": []},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "get_next_meeting",
        "title": "Get Next Meeting",
        "description": "Get the next upcoming calendar event.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "now": {"type": ["string", "null"], "description": "ISO datetime"},
            },
        },
    },
    {
        "name": "get_event",
        "title": "Get Event",
        "description": "Retrieve a single calendar event by ID or stable reference.",
        "inputSchema": {
            "type": "object",
            "required": ["identifier"],
            "properties": {
                "identifier": {"type": "string"},
            },
        },
    },
    {
        "name": "get_event_attendees",
        "title": "Get Event Attendees",
        "description": "Get attendee emails for a calendar event.",
        "inputSchema": {
            "type": "object",
            "required": ["identifier"],
            "properties": {
                "identifier": {"type": "string"},
            },
        },
    },
    {
        "name": "list_reminders",
        "title": "List Reminders",
        "description": "List Apple Reminders items, optionally filtered by list or due date.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "list_names": {"type": "array", "items": {"type": "string"}, "default": []},
                "include_completed": {"type": ["boolean", "null"]},
                "due_before": {"type": ["string", "null"], "description": "ISO datetime"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "get_reminder",
        "title": "Get Reminder",
        "description": "Retrieve a single Apple Reminder by id or stable reference.",
        "inputSchema": {
            "type": "object",
            "required": ["identifier"],
            "properties": {
                "identifier": {"type": "string"},
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Tool dispatch
# ---------------------------------------------------------------------------


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _mailbox_to_dict(m: Any) -> dict[str, Any]:
    return m.model_dump(mode="json") if hasattr(m, "model_dump") else {}


def _message_to_dict(m: Any) -> dict[str, Any]:
    return m.model_dump(mode="json") if hasattr(m, "model_dump") else {}


def _event_to_dict(e: Any) -> dict[str, Any]:
    return e.model_dump(mode="json") if hasattr(e, "model_dump") else {}


def _reminder_to_dict(r: Any) -> dict[str, Any]:
    return r.model_dump(mode="json") if hasattr(r, "model_dump") else {}


def _dispatch_tool(
    provider: NativeAppleDataProvider, name: str, args: dict[str, Any]
) -> dict[str, Any]:
    if name == "list_mailboxes":
        items = provider.list_mailboxes(account=args.get("account"))
        return {"mailboxes": [_mailbox_to_dict(m) for m in items]}

    if name == "search_mail":
        items = provider.search_mail(
            args.get("query", ""),
            account=args.get("account"),
            mailbox=args.get("mailbox"),
            unread_only=args.get("unread_only"),
            flagged_only=args.get("flagged_only"),
            sender=args.get("sender"),
            subject=args.get("subject"),
            date_from=_parse_dt(args.get("date_from")),
            date_to=_parse_dt(args.get("date_to")),
            limit=int(args.get("limit", 20)),
        )
        return {"messages": [_message_to_dict(m) for m in items]}

    if name == "get_message":
        msg = provider.get_message(args["identifier"])
        return {"message": _message_to_dict(msg) if msg else None}

    if name == "list_upcoming_events":
        items = provider.list_upcoming_events(
            start=_parse_dt(args.get("start")),
            end=_parse_dt(args.get("end")),
            calendar_names=args.get("calendar_names") or [],
            limit=int(args.get("limit", 20)),
        )
        return {"events": [_event_to_dict(e) for e in items]}

    if name == "get_next_meeting":
        event = provider.get_next_meeting(now=_parse_dt(args.get("now")))
        return {"event": _event_to_dict(event) if event else None}

    if name == "get_event":
        event = provider.get_event(args["identifier"])
        return {"event": _event_to_dict(event) if event else None}

    if name == "get_event_attendees":
        emails = provider.get_event_attendees(args["identifier"])
        return {"attendees": [{"email": e} for e in emails]}

    if name == "list_reminders":
        items = provider.list_reminders(
            list_names=args.get("list_names") or [],
            include_completed=bool(args.get("include_completed", False)),
            due_before=_parse_dt(args.get("due_before")),
            limit=int(args.get("limit", 20)),
        )
        return {"reminders": [_reminder_to_dict(item) for item in items]}

    if name == "get_reminder":
        reminder = provider.get_reminder(args["identifier"])
        return {"reminder": _reminder_to_dict(reminder) if reminder else None}

    raise ValueError(f"Unknown tool: {name}")


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def _handle(request: dict[str, Any]) -> dict[str, Any]:
    req_id = str(request.get("id", "0"))
    method = request.get("method", "")
    params = request.get("params") or {}

    if method == "tools/list":
        return jsonrpc_success(req_id, {"tools": TOOL_DEFS, "nextCursor": None})

    if method == "resources/list":
        return jsonrpc_success(req_id, {"resources": [], "nextCursor": None})

    if method == "prompts/list":
        return jsonrpc_success(req_id, {"prompts": [], "nextCursor": None})

    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        provider = NativeAppleDataProvider()
        try:
            result = _dispatch_tool(provider, tool_name, arguments)
            return jsonrpc_success(req_id, result)
        except Exception as exc:
            return jsonrpc_error(req_id, "MCP_CALL_FAILED", str(exc))

    return jsonrpc_error(req_id, "METHOD_NOT_FOUND", f"Unknown method: {method}")


def main() -> None:
    raw = sys.stdin.read().strip()
    if not raw:
        sys.exit(1)
    try:
        request = json.loads(raw)
    except json.JSONDecodeError as exc:
        sys.stdout.write(
            json.dumps(
                jsonrpc_error("0", "PARSE_ERROR", f"Invalid JSON: {exc}"),
                ensure_ascii=True,
            )
        )
        sys.exit(0)

    response = _handle(request)
    sys.stdout.write(json.dumps(response, ensure_ascii=True, default=str))
    sys.exit(0)


if __name__ == "__main__":
    main()
