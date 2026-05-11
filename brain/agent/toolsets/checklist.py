"""Structured checklist tools for agent run planning."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from brain.chat.session_store import SessionStore

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


_EVENT_TYPE = "checklist_updated"
_METADATA_KEY = "checklist_state"
_SCHEMA_VERSION = "checklist.v1"
_MAX_ITEMS = 50
_MAX_TEXT = 1000
_STATUSES = {"pending", "in_progress", "completed", "blocked", "cancelled"}
_TERMINAL_STATUSES = {"completed", "cancelled"}


def register_checklist_tools(registry: "AgentToolRegistry") -> None:
    """Register structured checklist tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["checklist_read"] = ToolSpec(
        name="checklist_read",
        description=(
            "Read the current structured checklist for this run or session. "
            "Use this before resuming work after multiple tool calls or after "
            "checking a durable worker session."
        ),
        parameters={
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Optional session id. Defaults to the active run session.",
                },
                "include_completed": {
                    "type": "boolean",
                    "description": "Include completed and cancelled items, default true.",
                },
            },
        },
        fn=lambda args: _checklist_read(registry, args),
        metadata={
            "tool_family": "checklist",
            "search_aliases": ["plan", "tasks", "todo", "progress", "checklist"],
        },
    )

    registry.tools["checklist_update"] = ToolSpec(
        name="checklist_update",
        description=(
            "Replace or merge the structured checklist for this run or session. "
            "Exactly one item should normally be in_progress while work is active; "
            "completed or cancelled items should be reconciled before final response."
        ),
        parameters={
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Optional session id. Defaults to the active run session.",
                },
                "items": {
                    "type": "array",
                    "maxItems": _MAX_ITEMS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "Stable item id; generated when omitted.",
                            },
                            "content": {"type": "string", "description": "Work item text"},
                            "status": {
                                "type": "string",
                                "enum": sorted(_STATUSES),
                                "description": "Lifecycle status",
                            },
                            "note": {
                                "type": "string",
                                "description": "Optional concise status note",
                            },
                        },
                        "required": ["content", "status"],
                    },
                    "description": "Checklist items to store.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["replace", "merge"],
                    "description": "replace stores exactly items; merge updates by id and appends new items.",  # noqa: E501
                },
                "reason": {
                    "type": "string",
                    "description": "Optional reason for the update.",
                },
            },
            "required": ["items"],
        },
        fn=lambda args: _checklist_update(registry, args),
        metadata={
            "tool_family": "checklist",
            "risk_tags": ["write"],
            "search_aliases": ["plan", "tasks", "todo", "progress", "checklist"],
        },
    )
    registry._write_tools.add("checklist_update")


def _checklist_read(
    registry: "AgentToolRegistry",
    arguments: dict[str, Any],
) -> dict[str, Any]:
    session_id = _session_id(registry, arguments)
    state, source = _load_state(registry, session_id=session_id)
    items = list(state.get("items", []))
    if not bool(arguments.get("include_completed", True)):
        items = [item for item in items if item.get("status") not in _TERMINAL_STATUSES]
    counts = _counts(items)
    return {
        "schema_version": _SCHEMA_VERSION,
        "session_id": session_id,
        "items": items,
        "counts": counts,
        "open_items": counts["pending"] + counts["in_progress"] + counts["blocked"],
        "source": source,
        "updated_at": state.get("updated_at", ""),
        "reason": state.get("reason", ""),
    }


def _checklist_update(
    registry: "AgentToolRegistry",
    arguments: dict[str, Any],
) -> dict[str, Any]:
    raw_items = arguments.get("items")
    if not isinstance(raw_items, list):
        return {"error": "items must be a list"}
    mode = str(arguments.get("mode") or "replace").strip().lower()
    if mode not in {"replace", "merge"}:
        return {"error": "mode must be replace or merge"}
    session_id = _session_id(registry, arguments)
    incoming = _normalize_items(raw_items)
    if isinstance(incoming, dict):
        return incoming

    current_state, _source = _load_state(registry, session_id=session_id)
    current_items = list(current_state.get("items", []))
    items = _merge_items(current_items, incoming) if mode == "merge" else incoming
    if len(items) > _MAX_ITEMS:
        return {"error": f"items cannot exceed {_MAX_ITEMS}"}
    state = {
        "schema_version": _SCHEMA_VERSION,
        "session_id": session_id,
        "items": items,
        "counts": _counts(items),
        "updated_at": _utc_now(),
        "reason": str(arguments.get("reason") or "").strip()[:_MAX_TEXT],
    }
    _store_state(registry, state)
    event_id = _append_event(registry, session_id=session_id, state=state)
    return {
        **state,
        "ok": True,
        "event_id": event_id,
        "open_items": (
            state["counts"]["pending"] + state["counts"]["in_progress"] + state["counts"]["blocked"]
        ),
    }


def _session_id(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> str:
    explicit = str(arguments.get("session_id") or "").strip()
    if explicit:
        return explicit
    run_context = registry._current_run_context()
    if run_context is not None and run_context.session_id:
        return run_context.session_id
    return ""


def _load_state(
    registry: "AgentToolRegistry",
    *,
    session_id: str,
) -> tuple[dict[str, Any], str]:
    run_context = registry._current_run_context()
    if run_context is not None:
        state = run_context.metadata.get(_METADATA_KEY)
        if _is_state(state) and (not session_id or state.get("session_id") == session_id):
            return dict(state), "run_context"
    if session_id:
        state = _latest_event_state(registry, session_id)
        if state is not None:
            if run_context is not None and run_context.session_id == session_id:
                run_context.metadata[_METADATA_KEY] = dict(state)
            return state, "session_events"
    return _empty_state(session_id), "empty"


def _store_state(registry: "AgentToolRegistry", state: dict[str, Any]) -> None:
    run_context = registry._current_run_context()
    if run_context is not None:
        run_context.metadata[_METADATA_KEY] = dict(state)


def _append_event(
    registry: "AgentToolRegistry",
    *,
    session_id: str,
    state: dict[str, Any],
) -> int | None:
    if not session_id:
        return None
    return SessionStore(registry.event_log).append_event(session_id, _EVENT_TYPE, state)


def _latest_event_state(
    registry: "AgentToolRegistry",
    session_id: str,
) -> dict[str, Any] | None:
    events = SessionStore(registry.event_log).list_events(
        session_id,
        event_types=[_EVENT_TYPE],
        limit=200,
    )
    for event in reversed(events):
        if _is_state(event.payload):
            return dict(event.payload)
    return None


def _is_state(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("schema_version") == _SCHEMA_VERSION
        and isinstance(value.get("items"), list)
    )


def _empty_state(session_id: str) -> dict[str, Any]:
    return {
        "schema_version": _SCHEMA_VERSION,
        "session_id": session_id,
        "items": [],
        "counts": _counts([]),
        "updated_at": "",
        "reason": "",
    }


def _normalize_items(raw_items: Iterable[Any]) -> list[dict[str, str]] | dict[str, str]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            return {"error": f"item {index} must be an object"}
        content = str(raw.get("content") or raw.get("task") or "").strip()
        if not content:
            return {"error": f"item {index} content is required"}
        status = str(raw.get("status") or "pending").strip().lower()
        if status not in _STATUSES:
            return {"error": f"item {index} has unsupported status: {status}"}
        item_id = _clean_id(raw.get("id")) or f"item_{index}"
        if item_id in seen:
            return {"error": f"duplicate item id: {item_id}"}
        seen.add(item_id)
        item = {
            "id": item_id,
            "content": content[:_MAX_TEXT],
            "status": status,
        }
        note = str(raw.get("note") or "").strip()
        if note:
            item["note"] = note[:_MAX_TEXT]
        items.append(item)
    return items


def _merge_items(
    current_items: list[Any],
    incoming_items: list[dict[str, str]],
) -> list[dict[str, str]]:
    normalized_current = [
        item for item in current_items if isinstance(item, dict) and _clean_id(item.get("id"))
    ]
    incoming_by_id = {item["id"]: item for item in incoming_items}
    merged: list[dict[str, str]] = []
    used: set[str] = set()
    for current in normalized_current:
        item_id = _clean_id(current.get("id"))
        if not item_id:
            continue
        replacement = incoming_by_id.get(item_id)
        if replacement is not None:
            merged.append(replacement)
            used.add(item_id)
        else:
            merged.append(
                {
                    "id": item_id,
                    "content": str(current.get("content") or "")[:_MAX_TEXT],
                    "status": str(current.get("status") or "pending"),
                    **(
                        {"note": str(current.get("note"))[:_MAX_TEXT]}
                        if current.get("note")
                        else {}
                    ),
                }
            )
    for item in incoming_items:
        if item["id"] not in used:
            merged.append(item)
    return merged


def _counts(items: list[dict[str, Any]]) -> dict[str, int]:
    counts = {status: 0 for status in sorted(_STATUSES)}
    for item in items:
        status = str(item.get("status") or "pending")
        if status in counts:
            counts[status] += 1
    counts["total"] = len(items)
    return counts


def _clean_id(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in text)
    return "_".join(part for part in cleaned.split("_") if part)[:80]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


__all__ = [
    "register_checklist_tools",
]
