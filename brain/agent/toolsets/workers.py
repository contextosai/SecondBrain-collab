"""Durable worker-session tools for the agent registry."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from brain.background_sessions.models import (
    BackgroundSessionCheckpoint,
    BackgroundSessionRecord,
    BackgroundSessionStartRequest,
)
from brain.background_sessions.runtime import cancel_background_session, start_background_session
from brain.background_sessions.store import BackgroundSessionStore, process_is_alive
from brain.chat.session_store import SessionStore

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_VALID_STATUSES = {
    "queued",
    "running",
    "awaiting_approval",
    "paused",
    "recovering",
    *_TERMINAL_STATUSES,
}
_MAX_SESSIONS = 200
_MAX_CHECKPOINTS = 50
_MAX_ARTIFACTS = 100
_MAX_EVENTS = 200
_MAX_OPERATOR_UPDATES = 20


def register_worker_tools(registry: "AgentToolRegistry") -> None:
    """Register durable worker-session tools on an AgentToolRegistry instance."""
    from brain.agent.tools import ToolSpec

    registry.tools["worker_start"] = ToolSpec(
        name="worker_start",
        description=(
            "Start a durable background worker session and return immediately "
            "with a session id. Use this for long-running work that should be "
            "checked later instead of blocking the current turn."
        ),
        parameters={
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Work objective for the session"},
                "title": {
                    "type": "string",
                    "description": "Optional short display title",
                },
                "session_id": {
                    "type": "string",
                    "description": "Optional caller-supplied durable session id",
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory. Defaults to the configured repo root.",
                },
                "provider": {
                    "type": "string",
                    "description": "Provider to use for the native chat runner",
                },
                "model": {"type": "string", "description": "Optional model name"},
                "web_mode": {
                    "type": "string",
                    "enum": ["on", "off", "auto"],
                    "description": "Web access mode for the worker session",
                },
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Retrieval depth for context gathering",
                },
                "agent_profile": {
                    "type": "string",
                    "description": "Optional agent profile name",
                },
                "tool_sets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional tool sets available to the session",
                },
                "permission_mode": {
                    "type": "string",
                    "description": "Permission mode for the worker session",
                },
                "approval_mode": {
                    "type": "string",
                    "description": "Approval mode for the worker session",
                },
                "think_level": {
                    "type": "string",
                    "enum": ["off", "low", "medium", "high"],
                    "description": "Reasoning budget hint for the worker session",
                },
                "context_topic": {
                    "type": "string",
                    "description": "Optional context topic for retrieval",
                },
                "no_context": {
                    "type": "boolean",
                    "description": "Skip automatic context gathering when true",
                },
                "max_retries": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 10,
                    "description": "Maximum recovery retries",
                },
                "expires_at": {
                    "type": "string",
                    "description": "Optional ISO timestamp after which the session expires",
                },
                "metadata": {
                    "type": "object",
                    "description": "Optional JSON metadata to store with the session",
                },
            },
            "required": ["goal"],
        },
        fn=lambda args: _worker_start(registry, args),
        metadata={
            "tool_family": "workers",
            "risk_tags": ["write", "background"],
            "search_aliases": ["background", "session", "start_task", "long_running"],
        },
    )
    registry._write_tools.add("worker_start")

    registry.tools["worker_check"] = ToolSpec(
        name="worker_check",
        description=(
            "Check a durable worker session and return status, checkpoints, "
            "artifacts, and optional runtime events."
        ),
        parameters={
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Worker session id"},
                "checkpoint_limit": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": _MAX_CHECKPOINTS,
                    "description": "Maximum checkpoints to include",
                },
                "artifact_limit": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": _MAX_ARTIFACTS,
                    "description": "Maximum artifacts to include",
                },
                "include_events": {
                    "type": "boolean",
                    "description": "Include recent session events",
                },
                "event_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_EVENTS,
                    "description": "Maximum events to include when include_events is true",
                },
            },
            "required": ["session_id"],
        },
        fn=lambda args: _worker_check(registry, args),
        metadata={
            "tool_family": "workers",
            "search_aliases": ["background", "session", "status", "check_task"],
        },
    )

    registry.tools["worker_list"] = ToolSpec(
        name="worker_list",
        description="List durable worker sessions, optionally filtered by lifecycle status.",
        parameters={
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": sorted(_VALID_STATUSES),
                    "description": "Optional lifecycle status filter",
                },
                "active_only": {
                    "type": "boolean",
                    "description": "Only include non-terminal sessions",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_SESSIONS,
                    "description": "Maximum sessions to return",
                },
            },
        },
        fn=lambda args: _worker_list(registry, args),
        metadata={
            "tool_family": "workers",
            "search_aliases": ["background", "session", "list_tasks"],
        },
    )

    registry.tools["worker_update"] = ToolSpec(
        name="worker_update",
        description=(
            "Record a durable operator update for a worker session. The note is "
            "stored in session metadata, checkpoints, and runtime events for "
            "future inspection or resume decisions."
        ),
        parameters={
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Worker session id"},
                "message": {"type": "string", "description": "Operator update text"},
            },
            "required": ["session_id", "message"],
        },
        fn=lambda args: _worker_update(registry, args),
        metadata={
            "tool_family": "workers",
            "risk_tags": ["write"],
            "search_aliases": ["background", "session", "note_task", "update_task"],
        },
    )
    registry._write_tools.add("worker_update")

    registry.tools["worker_cancel"] = ToolSpec(
        name="worker_cancel",
        description="Cancel a durable worker session and record the cancellation checkpoint.",
        parameters={
            "type": "object",
            "properties": {"session_id": {"type": "string", "description": "Worker session id"}},
            "required": ["session_id"],
        },
        fn=lambda args: _worker_cancel(registry, args),
        metadata={
            "tool_family": "workers",
            "risk_tags": ["write"],
            "search_aliases": ["background", "session", "cancel_task"],
        },
    )
    registry._write_tools.add("worker_cancel")


def _worker_start(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    goal = str(arguments.get("goal") or "").strip()
    if not goal:
        return {"error": "goal is required"}
    try:
        request_kwargs: dict[str, Any] = {
            "goal": goal,
            "title": _optional_string(arguments.get("title")) or "",
            "cwd": _default_cwd(registry, arguments.get("cwd")),
            "provider": _provider(registry, arguments),
            "model": _optional_string(arguments.get("model"))
            or getattr(registry, "active_model", None),
            "web_mode": _web_mode(arguments.get("web_mode")),
            "top_k": _bounded_int(arguments.get("top_k"), default=8, minimum=1, maximum=50),
            "agent_profile": _optional_string(arguments.get("agent_profile")),
            "tool_sets": _string_list(arguments.get("tool_sets")) or None,
            "permission_mode": _permission_mode(registry, arguments),
            "approval_mode": _optional_string(arguments.get("approval_mode")),
            "think_level": _optional_string(arguments.get("think_level")),
            "context_topic": _optional_string(arguments.get("context_topic")),
            "no_context": bool(arguments.get("no_context", False)),
            "detach": True,
            "max_retries": _bounded_int(
                arguments.get("max_retries"), default=0, minimum=0, maximum=10
            ),
            "expires_at": _optional_string(arguments.get("expires_at")),
            "metadata": {
                **_metadata(arguments.get("metadata")),
                "started_by": "worker_start",
            },
        }
        if session_id := _optional_string(arguments.get("session_id")):
            request_kwargs["session_id"] = session_id
        request = BackgroundSessionStartRequest(**request_kwargs)
        record = start_background_session(
            services=_services_for_registry(registry),
            request=request,
            schedule=True,
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return {
        "ok": True,
        "session": _record_payload(record),
        "hint": "Use worker_check with this session_id to inspect progress.",
    }


def _worker_check(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    session_id = str(arguments.get("session_id") or "").strip()
    if not session_id:
        return {"error": "session_id is required"}
    store = _store(registry)
    record = store.get(session_id)
    if record is None:
        return {"error": f"Unknown worker session: {session_id}"}
    checkpoint_limit = _bounded_int(
        arguments.get("checkpoint_limit"),
        default=10,
        minimum=0,
        maximum=_MAX_CHECKPOINTS,
    )
    artifact_limit = _bounded_int(
        arguments.get("artifact_limit"),
        default=20,
        minimum=0,
        maximum=_MAX_ARTIFACTS,
    )
    payload = {
        "session": _record_payload(record),
        "checkpoints": _checkpoint_payloads(store, session_id, checkpoint_limit),
        "artifacts": _artifact_payloads(store, session_id, artifact_limit),
        "terminal": record.status in _TERMINAL_STATUSES,
    }
    if bool(arguments.get("include_events", False)):
        payload["events"] = _event_payloads(
            registry,
            session_id,
            limit=_bounded_int(
                arguments.get("event_limit"),
                default=50,
                minimum=1,
                maximum=_MAX_EVENTS,
            ),
        )
    return payload


def _worker_list(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    status = _optional_string(arguments.get("status"))
    if status and status not in _VALID_STATUSES:
        return {"error": f"Unsupported status: {status}"}
    limit = _bounded_int(arguments.get("limit"), default=25, minimum=1, maximum=_MAX_SESSIONS)
    rows = _store(registry).list(status=status, limit=limit)
    if bool(arguments.get("active_only", False)):
        rows = [row for row in rows if row.status not in _TERMINAL_STATUSES]
    return {
        "sessions": [_record_payload(row, compact=True) for row in rows],
        "count": len(rows),
        "limit": limit,
    }


def _worker_update(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    session_id = str(arguments.get("session_id") or "").strip()
    message = str(arguments.get("message") or "").strip()
    if not session_id:
        return {"error": "session_id is required"}
    if not message:
        return {"error": "message is required"}
    store = _store(registry)
    current = store.get(session_id)
    if current is None:
        return {"error": f"Unknown worker session: {session_id}"}

    now = _utc_now()
    entry = {"created_at": now, "message": message[:4000], "source": "worker_update"}
    prior = current.metadata.get("operator_updates")
    updates = [item for item in prior if isinstance(item, dict)] if isinstance(prior, list) else []
    updates = [*updates[-(_MAX_OPERATOR_UPDATES - 1) :], entry]
    record = store.update(
        session_id,
        metadata={
            **current.metadata,
            "operator_updates": updates,
            "last_operator_update_at": now,
        },
    )
    checkpoint = store.add_checkpoint(
        BackgroundSessionCheckpoint(
            session_id=session_id,
            sequence=store.next_checkpoint_sequence(session_id),
            checkpoint_type="operator_update",
            status=record.status,
            summary_text=message[:1000],
            context={"source": "worker_update"},
            resume_cursor=f"operator_update:{session_id}:{len(updates)}",
        )
    )
    event_id = SessionStore(registry.event_log).append_event(
        session_id,
        "operator_update",
        {
            "message": message[:4000],
            "checkpoint_id": checkpoint.checkpoint_id,
        },
    )
    return {
        "ok": True,
        "session": _record_payload(record),
        "checkpoint": checkpoint.model_dump(mode="json"),
        "event_id": event_id,
    }


def _worker_cancel(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    session_id = str(arguments.get("session_id") or "").strip()
    if not session_id:
        return {"error": "session_id is required"}
    try:
        record = cancel_background_session(
            services=_services_for_registry(registry),
            session_id=session_id,
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return {"ok": True, "session": _record_payload(record)}


def _store(registry: "AgentToolRegistry") -> BackgroundSessionStore:
    return BackgroundSessionStore(Path(registry.settings.paths.db_path))


def _services_for_registry(registry: "AgentToolRegistry") -> SimpleNamespace:
    return SimpleNamespace(settings=registry.settings, event_log=registry.event_log)


def _default_cwd(registry: "AgentToolRegistry", value: Any) -> str | None:
    explicit = _optional_string(value)
    if explicit:
        return explicit
    root = getattr(getattr(registry.settings, "shell_exec", None), "cwd_root", None)
    return str(root) if root else None


def _provider(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> str:
    return (
        _optional_string(arguments.get("provider"))
        or getattr(registry, "active_provider_name", None)
        or "openai"
    )


def _permission_mode(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> str | None:
    explicit = _optional_string(arguments.get("permission_mode"))
    if explicit:
        return explicit
    mode = getattr(registry, "_permission_mode", None)
    value = getattr(mode, "value", None)
    return str(value) if value else None


def _web_mode(value: Any) -> str:
    mode = _optional_string(value) or "auto"
    return mode if mode in {"on", "off", "auto"} else "auto"


def _metadata(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _optional_string(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return min(max(parsed, minimum), maximum)


def _record_payload(record: BackgroundSessionRecord, *, compact: bool = False) -> dict[str, Any]:
    payload = record.model_dump(mode="json")
    payload["process_alive"] = process_is_alive(record.process_id)
    if compact:
        return {
            key: payload.get(key)
            for key in (
                "session_id",
                "title",
                "goal",
                "status",
                "provider",
                "model",
                "cwd",
                "process_id",
                "process_alive",
                "last_heartbeat_at",
                "last_error",
                "created_at",
                "updated_at",
                "started_at",
                "ended_at",
            )
        }
    return payload


def _checkpoint_payloads(
    store: BackgroundSessionStore, session_id: str, limit: int
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    return [
        checkpoint.model_dump(mode="json")
        for checkpoint in store.list_checkpoints(session_id, limit=limit)
    ]


def _artifact_payloads(
    store: BackgroundSessionStore, session_id: str, limit: int
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    return [
        artifact.model_dump(mode="json")
        for artifact in store.list_artifacts(session_id, limit=limit)
    ]


def _event_payloads(
    registry: "AgentToolRegistry",
    session_id: str,
    *,
    limit: int,
) -> list[dict[str, Any]]:
    events = SessionStore(registry.event_log).list_events(session_id, limit=limit)
    return [
        {
            "event_id": event.event_id,
            "session_id": event.session_id,
            "ts": event.ts,
            "type": event.type,
            "payload": event.payload,
        }
        for event in events
    ]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _error(exc: Exception) -> dict[str, Any]:
    return {"error": str(exc), "error_type": type(exc).__name__}


__all__ = [
    "register_worker_tools",
]
