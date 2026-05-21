"""Payload builders for serve routes."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from brain.agent.subagent_store import SubAgentStore
from brain.agent_runtime.policy import PermissionPolicy
from brain.background_sessions.automations import BackgroundSessionAutomationStore
from brain.background_sessions.models import BackgroundSessionRecord
from brain.background_sessions.session_channel import background_session_channel_projection
from brain.background_sessions.store import BackgroundSessionStore
from brain.chat.session_store import SessionStore
from brain.memory.review_queue import MemoryReviewQueueStore
from brain.open_loops import scan_open_loops
from brain.runtime.quota import QuotaLedger, QuotaManager, QuotaPolicy
from brain.workflows.automations import WorkflowAutomationStore

from .services import (
    ServeServices,
    agent_profiles_payload,
    integration_store,
    memory_store,
    parse_iso_ts,
)


def approval_payload_for(argv: list[str], cwd: str) -> dict[str, Any]:
    pattern = PermissionPolicy.command_pattern(argv, cwd, namespace="sb.serve.cli")
    return {
        "argv": argv,
        "cwd": cwd,
        "display": PermissionPolicy.command_display(argv),
        "pattern": pattern,
        "reason": "Side-effecting CLI command requires explicit approval.",
        "subject": "CLI command",
    }


def approval_payload_for_n8n_tool(tool_id: str, args: dict[str, Any]) -> dict[str, Any]:
    canonical_args = json.dumps(args, sort_keys=True, ensure_ascii=True, default=str)
    pattern = PermissionPolicy.command_pattern(
        ["n8n_tool", tool_id, canonical_args],
        "",
        namespace="sb.serve.n8n",
    )
    return {
        "argv": ["n8n_tool", tool_id, canonical_args],
        "cwd": "",
        "display": f"{tool_id} {canonical_args}",
        "pattern": pattern,
        "reason": "n8n inbound tool invocation requires explicit approval.",
        "subject": "n8n inbound tool",
        "tool_id": tool_id,
        "tool_args": args,
    }


def _single_line_text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split()).strip()
    return text or None


def _block_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.rstrip()
    return text if text.strip() else None


def _with_trace_fields(
    payload: dict[str, Any],
    thinking_parts: list[str],
    reflection_parts: list[str],
) -> dict[str, Any]:
    enriched = dict(payload)
    thinking_text = _block_text(enriched.get("thinking_text"))
    reflection_text = _block_text(enriched.get("reflection_text"))
    if thinking_text is None:
        thinking_text = "\n\n".join(part for part in thinking_parts if part.strip()).strip()
        if thinking_text:
            enriched["thinking_text"] = thinking_text
    if reflection_text is None:
        reflection_text = "\n\n".join(part for part in reflection_parts if part.strip()).strip()
        if reflection_text:
            enriched["reflection_text"] = reflection_text
    if thinking_text and "thinking_char_count" not in enriched:
        enriched["thinking_char_count"] = len(thinking_text)
    if reflection_text and "reflection_char_count" not in enriched:
        enriched["reflection_char_count"] = len(reflection_text)
    return enriched


def _completed_turns_with_traces(events: list[Any]) -> list[dict[str, Any]]:
    completed_turns: list[dict[str, Any]] = []
    thinking_parts: list[str] = []
    reflection_parts: list[str] = []
    for event in events:
        payload = event.payload if isinstance(getattr(event, "payload", None), dict) else {}
        event_type = str(getattr(event, "type", ""))
        if event_type == "thinking":
            text = _block_text(payload.get("text"))
            if text:
                thinking_parts.append(text)
            continue
        if event_type == "reflection":
            text = _block_text(payload.get("text") or payload.get("reflection"))
            if text:
                reflection_parts.append(text)
            continue
        if event_type == "completed" and payload:
            completed_turns.append(_with_trace_fields(payload, thinking_parts, reflection_parts))
            thinking_parts = []
            reflection_parts = []
    return completed_turns


def _json_block(value: Any) -> str | None:
    if isinstance(value, (dict, list)) and value:
        return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True)
    return None


def _approval_scope_options(
    *,
    agent_id: Any,
    person_id: Any,
) -> tuple[list[dict[str, str]], str]:
    options: list[dict[str, str]] = []
    agent_text = _single_line_text(agent_id)
    person_text = _single_line_text(person_id)
    if agent_text:
        options.append(
            {
                "value": "agent",
                "label": "This agent",
                "description": f"Future matching requests from agent `{agent_text}` only.",
            }
        )
    if person_text:
        options.append(
            {
                "value": "person",
                "label": "This person",
                "description": f"Future matching requests for operator `{person_text}` only.",
            }
        )
    options.append(
        {
            "value": "global",
            "label": "Global",
            "description": "Future matching requests from any agent or person.",
        }
    )
    if person_text:
        return options, "person"
    if agent_text:
        return options, "agent"
    return options, "global"


def serialize_approval_request(row: dict[str, Any]) -> dict[str, Any]:
    payload = row.get("payload", {})
    if not isinstance(payload, dict):
        payload = {}

    approval = {**row, "payload": payload}
    rule_scope_options, default_rule_scope = _approval_scope_options(
        agent_id=row.get("agent_id"),
        person_id=payload.get("person_id"),
    )
    argv = payload.get("argv")
    command_display = PermissionPolicy.command_display(argv) if isinstance(argv, list) else None
    subject = (
        _single_line_text(payload.get("subject"))
        or _single_line_text(payload.get("command_name"))
        or _single_line_text(row.get("tool_name"))
        or "Approval request"
    )
    display = (
        _single_line_text(payload.get("display"))
        or command_display
        or _single_line_text(row.get("tool_name"))
        or _single_line_text(row.get("request_id"))
        or "Approval request"
    )
    reason = _single_line_text(payload.get("reason"))
    pattern = _single_line_text(payload.get("pattern"))
    cwd = _single_line_text(payload.get("cwd"))
    diff = _block_text(payload.get("tool_diff") or payload.get("diff"))
    slash_input = _block_text(payload.get("slash_input"))
    goal = _block_text(payload.get("goal"))
    chat_turn = payload.get("chat_turn")
    chat_payload = chat_turn if isinstance(chat_turn, dict) else {}
    chat_message = _block_text(chat_payload.get("message") or chat_payload.get("input"))
    tool_arguments = payload.get("tool_arguments")
    tool_args = payload.get("tool_args")

    preview_kind: str | None = None
    preview_title: str | None = None
    preview_text: str | None = None

    if diff:
        preview_kind = "diff"
        preview_title = "Diff preview"
        preview_text = diff
    elif slash_input:
        preview_kind = "slash_command"
        preview_title = "Slash command"
        preview_text = slash_input
    elif command_display:
        preview_kind = "command"
        preview_title = "Command preview"
        preview_text = command_display
    else:
        tool_arguments_json = _json_block(tool_arguments)
        tool_args_json = _json_block(tool_args)
        if tool_arguments_json:
            preview_kind = "tool_arguments"
            preview_title = "Tool arguments"
            preview_text = tool_arguments_json
        elif tool_args_json:
            preview_kind = "tool_args"
            preview_title = "Tool arguments"
            preview_text = tool_args_json
        elif goal:
            preview_kind = "goal"
            preview_title = "Goal"
            preview_text = goal
        elif chat_message:
            preview_kind = "chat_message"
            preview_title = "Chat request"
            preview_text = chat_message

    approval.update(
        {
            "subject": subject,
            "display": display,
            "reason": reason,
            "pattern": pattern,
            "command_display": command_display,
            "cwd": cwd,
            "preview_kind": preview_kind,
            "preview_title": preview_title,
            "preview_text": preview_text,
            "persist_rule_supported": bool(pattern),
            "chat_message": chat_message,
            "chat_provider": _single_line_text(chat_payload.get("provider")),
            "chat_model": _single_line_text(chat_payload.get("model")),
            "slash_input": slash_input,
            "goal": goal,
            "background_session_id": _single_line_text(payload.get("background_session_id")),
            "tool_arguments": tool_arguments if isinstance(tool_arguments, dict) else None,
            "tool_args": tool_args if isinstance(tool_args, dict) else None,
            "tool_id": _single_line_text(payload.get("tool_id")),
            "rule_scope_options": rule_scope_options,
            "default_rule_scope": default_rule_scope,
        }
    )
    return approval


def pending_approval_count(services: ServeServices) -> int:
    counts = services.approval_policy.pending_request_counts(stale_after_hours=24.0)
    return int(counts.get("pending", 0) or 0)


def memory_counts(services: ServeServices) -> dict[str, int]:
    store = memory_store(services.settings, event_log=services.event_log)
    if store is None:
        return {"working_memory": 0, "episodes": 0, "episodic_events": 0, "long_term": 0}
    return {
        "working_memory": len(store.wm_list_all(limit=1000)),
        "episodes": len(store.ep_list(limit=1000)),
        "episodic_events": len(store.ee_list_all(limit=1000)),
        "long_term": len(store.ltm_list(limit=1000)),
    }


def serialize_tool_call(row: dict[str, Any]) -> dict[str, Any]:
    payload = dict(row)
    for key in ("tool_args_json", "tool_result_json", "metadata_json"):
        if isinstance(payload.get(key), str):
            try:
                payload[key] = json.loads(payload[key])
            except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
    return payload


LAYER_COPY: dict[str, dict[str, str]] = {
    "prana": {
        "label": "Budget + queue pressure",
        "influence": "Tracks runtime budget, energy, queue pressure, and admission control.",
    },
    "indriya": {
        "label": "Source intake + provenance",
        "influence": "Normalizes source intake, perception, payloads, and input provenance.",
    },
    "dhyana": {
        "label": "Focus + interrupt buffering",
        "influence": "Controls focus, buffers interrupts, and maintains attention lock.",
    },
    "manas": {
        "label": "Working memory + salience",
        "influence": "Assembles working memory, salience, and active context.",
    },
    "ahamkara": {
        "label": "Identity + role frame",
        "influence": "Maintains runtime identity, role, ownership, and constraints.",
    },
    "sankalpa": {
        "label": "Intent + alignment score",
        "influence": "Tracks active intent, goal commitment, and alignment score.",
    },
    "buddhi": {
        "label": "Judgment + strategy selection",
        "influence": "Selects strategy, calibrates confidence, compares alternatives, and emits decision records.",
    },
    "viveka": {
        "label": "Policy + evidence gate",
        "influence": "Applies discernment, policy, risk checks, and evidence sufficiency.",
    },
    "sabha": {
        "label": "Multi-role deliberation",
        "influence": "Runs multi-role deliberation before weak or risky action.",
    },
    "karma": {
        "label": "Action ledger + outcomes",
        "influence": "Records action ledger, outcomes, regrets, and lessons.",
    },
    "chitta": {
        "label": "Memory + consolidation",
        "influence": "Consolidates memory, recalls impressions, and controls memory promotion.",
    },
    "atman": {
        "label": "Witness/Sakshi audit",
        "influence": "Emits witness-style audit reflection, uncertainty, coherence, and quality reports.",
    },
    "bhava_monitor": {
        "label": "Pressure + recovery signals",
        "influence": "Detects pressure, degraded reasoning conditions, and recovery needs.",
    },
}


def _truncate(text: str, limit: int = 160) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def _status_label(value: str | None) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"completed", "success", "approved"}:
        return "ready"
    if normalized in {"failed", "error", "denied"}:
        return "attention"
    if normalized in {"pending", "running", "active"}:
        return "in_progress"
    return normalized or "unknown"


def _is_retrospective_pending_action(action: dict[str, Any]) -> bool:
    source = str(action.get("source") or "").strip().lower()
    description = " ".join(str(action.get("description") or "").split()).strip().lower()
    if source == "regret":
        return True
    return description.startswith("corrective:") or description.startswith("avoid ")


def _forward_pending_action_descriptions(
    pending_actions: list[dict[str, Any]],
    *,
    limit: int,
) -> list[str]:
    descriptions: list[str] = []
    for action in pending_actions:
        description = " ".join(str(action.get("description") or "").split()).strip()
        if not description or _is_retrospective_pending_action(action):
            continue
        descriptions.append(description)
        if len(descriptions) >= limit:
            break
    return descriptions


def antahkarana_ui_summary(summary: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(summary, dict):
        return None
    working_memory = summary.get("working_memory") or {}
    focus = summary.get("focus") or {}
    focus_payload = focus.get("payload") if isinstance(focus, dict) else {}
    focus_content = ""
    if isinstance(focus_payload, dict):
        focus_content = str(focus_payload.get("content") or "")
    active_goals = working_memory.get("active_goals") or []
    if not isinstance(active_goals, list):
        active_goals = []
    confidence = float(summary.get("confidence", 0.0) or 0.0)
    uncertainty = round(max(0.0, 1.0 - confidence), 3)
    blocked = bool(summary.get("blocked"))
    block_reason = str(summary.get("block_reason") or "")
    best_next_action = str(summary.get("best_next_action") or "").strip()
    next_actions = [best_next_action] if best_next_action else []
    if not next_actions and active_goals:
        next_actions = [f"Advance goal: {active_goals[0]}"]
    return {
        "trace_id": str(summary.get("trace_id") or ""),
        "cognition_summary": {
            "decision": str(summary.get("decision") or ""),
            "confidence": round(confidence, 3),
            "blocked": blocked,
            "uncertainty": uncertainty,
            "headline": (
                block_reason
                if blocked and block_reason
                else best_next_action or str(summary.get("decision") or "") or "Cognition ready"
            ),
        },
        "active_goal_ids": [str(goal) for goal in active_goals],
        "focus_state": {
            "attention_state": str(summary.get("attention_state") or ""),
            "focus_content": focus_content,
            "salience": summary.get("salience"),
        },
        "guardrail_status": {
            "state": "blocked" if blocked else "clear",
            "reason": block_reason,
        },
        "memory_effects": {
            "memory_id": str(summary.get("memory_id") or ""),
            "working_memory_keys": sorted(str(key) for key in working_memory.keys()),
            "karma_id": str(summary.get("karma_id") or ""),
        },
        "next_actions": next_actions,
        "uncertainty": uncertainty,
        "layer_highlights": {
            "identity": str(summary.get("i_sense") or ""),
            "themes": list((summary.get("identity_context") or {}).get("current_themes") or []),
        },
    }


def _latest_antahkarana_event(events: list[Any]) -> dict[str, Any] | None:
    for event in reversed(events):
        event_type = getattr(event, "type", None)
        if event_type == "antahkarana":
            payload = getattr(event, "payload", None)
            if isinstance(payload, dict):
                return payload
    return None


def _event_value(event: Any, key: str, default: Any = None) -> Any:
    if isinstance(event, dict):
        return event.get(key, default)
    return getattr(event, key, default)


def _event_payload(event: Any) -> dict[str, Any]:
    payload = _event_value(event, "payload", {})
    return dict(payload) if isinstance(payload, dict) else {"value": payload}


def _event_type(event: Any) -> str:
    return str(_event_value(event, "type", "") or "")


def _compact_session_event(event: Any) -> dict[str, Any]:
    payload = _event_payload(event)
    return {
        "event_id": _event_value(event, "event_id", None),
        "session_id": _event_value(event, "session_id", ""),
        "ts": _event_value(event, "ts", ""),
        "type": _event_type(event),
        "payload": payload,
    }


def _collect_inspection_events(
    events: list[Any],
    event_types: set[str],
    *,
    limit: int = 8,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event in reversed(events):
        if _event_type(event) not in event_types:
            continue
        rows.append(_compact_session_event(event))
        if len(rows) >= limit:
            break
    return list(reversed(rows))


def _session_inspection_payload(events: list[Any]) -> dict[str, Any]:
    event_counts: dict[str, int] = {}
    for event in events:
        event_type = _event_type(event)
        if not event_type:
            continue
        event_counts[event_type] = event_counts.get(event_type, 0) + 1

    context_warning_count = event_counts.get("context_warning", 0)
    context_compaction_count = event_counts.get("context_compacted", 0)
    return {
        "recent_tool_outcomes": _collect_inspection_events(events, {"tool_outcome"}),
        "policy_decisions": _collect_inspection_events(events, {"policy_decision"}),
        "compaction_warnings": _collect_inspection_events(
            events,
            {"context_warning", "context_compacted"},
        ),
        "transport_diagnostics": _collect_inspection_events(events, {"transport_diagnostic"}),
        "loop_warnings": _collect_inspection_events(events, {"loop_warning"}),
        "counts": {
            "tool_outcome_count": event_counts.get("tool_outcome", 0),
            "policy_decision_count": event_counts.get("policy_decision", 0),
            "context_warning_count": context_warning_count,
            "context_compaction_count": context_compaction_count,
            "compaction_warning_count": context_warning_count + context_compaction_count,
            "transport_diagnostic_count": event_counts.get("transport_diagnostic", 0),
            "loop_warning_count": event_counts.get("loop_warning", 0),
            "scanned_event_count": len(events),
        },
    }


ACTIVE_AGENT_HEALTH_STATUSES = {"queued", "running", "recovering", "awaiting_approval"}
RESUMABLE_AGENT_HEALTH_STATUSES = {
    "queued",
    "paused",
    "recovering",
    "failed",
    "awaiting_approval",
}
FAILED_TOOL_STATUSES = {"failed", "error", "timeout", "blocked", "denied"}
HEALTHY_TRANSPORT_STATUSES = {"", "ok", "ready", "healthy", "completed", "success"}
HEALTH_FLAG_PENALTY = {"critical": 35, "warning": 15, "info": 5}
PROGRESS_EVENT_TYPES = {
    "plan",
    "planning",
    "plan_update",
    "session_plan",
    "step_progress",
    "task_plan",
}
PROGRESS_TEXT_KEYS = (
    "plan",
    "summary_text",
    "description",
    "step",
    "action",
    "message",
    "goal",
    "title",
)


def _health_flag(
    code: str,
    label: str,
    severity: str,
    detail: str = "",
) -> dict[str, str]:
    row = {"code": code, "label": label, "severity": severity}
    if detail:
        row["detail"] = _truncate(detail, 180)
    return row


def _tool_status(row: dict[str, Any]) -> str:
    return str(row.get("status") or "").strip().lower()


def _tool_name(row: dict[str, Any]) -> str:
    return str(row.get("tool_name") or row.get("name") or "").strip()


def _event_summary(event: Any | None) -> dict[str, Any] | None:
    if event is None:
        return None
    payload = _event_payload(event)
    event_type = _event_type(event)
    summary = ""
    for key in (
        "summary_text",
        "reason",
        "message",
        "status",
        "outcome",
        "tool_name",
        "signal",
        "text",
    ):
        value = payload.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            summary = _truncate(str(value), 120)
            break
    if not summary:
        summary = event_type or "event"
    return {
        "event_id": _event_value(event, "event_id", None),
        "type": event_type,
        "ts": _event_value(event, "ts", ""),
        "summary": summary,
    }


def _tool_summary(tool_calls: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not tool_calls:
        return None
    latest = max(
        tool_calls,
        key=lambda row: (
            str(row.get("created_at") or ""),
            str(row.get("id") or ""),
        ),
    )
    return {
        "id": latest.get("id"),
        "name": _tool_name(latest),
        "status": str(latest.get("status") or ""),
        "latency_ms": latest.get("latency_ms"),
        "created_at": latest.get("created_at"),
    }


def _inspection_summary(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    payload = row.get("payload", {})
    if not isinstance(payload, dict):
        payload = {"value": payload}
    summary = ""
    for key in ("subject", "tool_name", "outcome", "status", "reason", "message", "signal"):
        value = payload.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            summary = _truncate(str(value), 120)
            break
    if not summary:
        summary = str(row.get("type") or "event")
    return {
        "event_id": row.get("event_id"),
        "type": str(row.get("type") or ""),
        "ts": row.get("ts") or "",
        "summary": summary,
        "subject": payload.get("subject") or payload.get("tool_name"),
        "outcome": payload.get("outcome") or payload.get("status"),
        "reason": payload.get("reason") or payload.get("message"),
    }


def _artifact_summary(artifacts: list[Any]) -> dict[str, Any] | None:
    if not artifacts:
        return None
    artifact = artifacts[0]
    if not isinstance(artifact, dict):
        artifact = artifact.model_dump(mode="json")
    return {
        "artifact_id": artifact.get("artifact_id"),
        "artifact_type": artifact.get("artifact_type"),
        "title": artifact.get("title") or artifact.get("artifact_type") or "Artifact",
        "uri": artifact.get("uri"),
        "role": artifact.get("role"),
        "created_at": artifact.get("created_at"),
    }


def _coerce_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None
    return None


def _usage_budget(events: list[Any]) -> dict[str, Any]:
    ledger = QuotaLedger.from_events(events)
    budget = ledger.budget_payload()
    usage_events = [event for event in events if _event_type(event) == "usage"]
    context_tokens_used = budget.get("context_tokens")
    context_budget_tokens = None
    for event in reversed(events):
        if _event_type(event) != "context_warning":
            continue
        payload = _event_payload(event)
        context_budget_tokens = int(_coerce_number(payload.get("budget_tokens")) or 0) or None
        break

    return {
        "input_tokens": budget.get("input_tokens", 0),
        "output_tokens": budget.get("output_tokens", 0),
        "cache_read_tokens": budget.get("cache_read_tokens", 0),
        "cache_creation_tokens": budget.get("cache_creation_tokens", 0),
        "total_tokens": budget.get("total_tokens", 0),
        "cost_usd": budget.get("cost_usd") or budget.get("estimated_cost_usd"),
        "usage_event_count": len(usage_events),
        "context_usage_pct": budget.get("context_usage_pct"),
        "context_tokens_used": context_tokens_used,
        "context_budget_tokens": context_budget_tokens,
    }


def _progress_signature(event: Any) -> str | None:
    event_type = _event_type(event).strip().lower()
    if event_type not in PROGRESS_EVENT_TYPES and "plan" not in event_type:
        return None
    payload = _event_payload(event)
    for key in PROGRESS_TEXT_KEYS:
        value = payload.get(key)
        if not isinstance(value, str | int | float):
            continue
        text = " ".join(str(value).split()).strip().lower()
        if len(text) >= 12:
            return text
    return None


def _latest_memory_timestamp(
    memory_review_proposals: list[dict[str, Any]],
    *,
    fallback: str | None,
) -> str:
    timestamps = [
        str(value)
        for proposal in memory_review_proposals
        for key in ("source_timestamp", "updated_at", "created_at")
        if (value := proposal.get(key))
    ]
    if timestamps:
        return max(timestamps)
    return str(fallback or "")


def _memory_spaces(
    background_session: BackgroundSessionRecord,
    *,
    memory_review_proposals: list[dict[str, Any]],
    memory_events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    proposal_items = [
        item
        for proposal in memory_review_proposals
        for item in proposal.get("items", [])
        if isinstance(item, dict)
    ]
    by_scope: dict[str, int] = {}
    confidence_values: list[float] = []
    promoted_ids: list[str] = []
    for proposal in memory_review_proposals:
        promoted_ids.extend(str(item) for item in proposal.get("applied_memory_ids", []) or [])
    for item in proposal_items:
        scope = str(item.get("scope") or "long_term")
        by_scope[scope] = by_scope.get(scope, 0) + 1
        confidence = _coerce_number(item.get("confidence"))
        if confidence is not None:
            confidence_values.append(confidence)
    avg_confidence = (
        round(sum(confidence_values) / len(confidence_values), 3) if confidence_values else None
    )
    latest_memory_ts = _latest_memory_timestamp(
        memory_review_proposals,
        fallback=background_session.updated_at or background_session.created_at,
    )
    return [
        {
            "space": "per_session",
            "owner": background_session.session_id,
            "source": background_session.session_id,
            "timestamp": latest_memory_ts,
            "confidence": avg_confidence,
            "proposals": by_scope.get("session", 0) + by_scope.get("working", 0),
            "events": len(memory_events),
            "rollback": "Discard unapproved session proposals or branch before applying them.",
        },
        {
            "space": "per_agent",
            "owner": background_session.agent_profile or background_session.engine,
            "source": background_session.agent_profile or background_session.engine,
            "timestamp": latest_memory_ts,
            "confidence": avg_confidence,
            "proposals": by_scope.get("agent", 0) + by_scope.get("per_agent", 0),
            "events": 0,
            "rollback": "Review agent-scoped proposals before promotion.",
        },
        {
            "space": "shared",
            "owner": "local",
            "source": "memory_review_queue",
            "timestamp": latest_memory_ts,
            "confidence": avg_confidence,
            "proposals": by_scope.get("shared", 0) + by_scope.get("team", 0),
            "events": 0,
            "rollback": "Keep shared memory proposal-only until operator approval.",
        },
        {
            "space": "promoted_durable",
            "owner": "long_term",
            "source": "memory_review_queue",
            "timestamp": latest_memory_ts,
            "confidence": avg_confidence,
            "proposals": by_scope.get("long_term", 0),
            "promoted_memory_ids": promoted_ids,
            "avg_confidence": avg_confidence,
            "rollback": "Use memory review applied ids to redact or supersede promoted memories.",
        },
    ]


def _audit_row(
    *,
    kind: str,
    label: str,
    status: str = "",
    ts: Any = "",
    event_id: Any = None,
    why: Any = "",
    policy: Any = "",
    evidence: Any = "",
    changed: Any = "",
    ref: Any = "",
) -> dict[str, Any]:
    return {
        "kind": kind,
        "label": _truncate(str(label or kind), 120),
        "status": str(status or ""),
        "ts": ts or "",
        "event_id": event_id,
        "why": _truncate(str(why or ""), 180),
        "policy": _truncate(str(policy or ""), 160),
        "evidence": _truncate(str(evidence or ""), 180),
        "changed": _truncate(str(changed or ""), 180),
        "ref": ref,
    }


def _audit_trail(
    *,
    events: list[Any],
    inspection: dict[str, Any],
    memory_review_proposals: list[dict[str, Any]],
    latest_tool: dict[str, Any] | None,
    latest_artifact: dict[str, Any] | None,
    safe_point: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    policy_decisions = inspection.get("policy_decisions") if isinstance(inspection, dict) else []
    if policy_decisions:
        policy = policy_decisions[-1]
        payload = policy.get("payload", {}) if isinstance(policy, dict) else {}
        if not isinstance(payload, dict):
            payload = {}
        rows.append(
            _audit_row(
                kind="policy_decision",
                label=payload.get("subject") or payload.get("tool_name") or "Policy decision",
                status=payload.get("outcome") or payload.get("status") or "",
                ts=policy.get("ts"),
                event_id=policy.get("event_id"),
                why=payload.get("reason"),
                policy=payload.get("policy") or payload.get("permission_mode"),
                ref=policy.get("event_id"),
            )
        )
    if latest_tool:
        rows.append(
            _audit_row(
                kind="tool_call",
                label=latest_tool.get("name") or "Tool call",
                status=latest_tool.get("status"),
                ts=latest_tool.get("created_at"),
                evidence="Tool observation store",
                changed="See tool result for side effects.",
                ref=latest_tool.get("id"),
            )
        )
    tool_outcomes = inspection.get("recent_tool_outcomes") if isinstance(inspection, dict) else []
    if tool_outcomes:
        outcome = tool_outcomes[-1]
        payload = outcome.get("payload", {}) if isinstance(outcome, dict) else {}
        if not isinstance(payload, dict):
            payload = {}
        rows.append(
            _audit_row(
                kind="tool_outcome",
                label=payload.get("tool_name") or "Tool outcome",
                status=payload.get("status") or payload.get("outcome") or "",
                ts=outcome.get("ts"),
                event_id=outcome.get("event_id"),
                evidence=payload.get("summary")
                or payload.get("result")
                or payload.get("tool_call_id"),
                ref=payload.get("tool_call_id") or outcome.get("event_id"),
            )
        )
    if safe_point:
        rows.append(
            _audit_row(
                kind="checkpoint",
                label=safe_point.get("kind") or "Checkpoint",
                status="recoverable",
                ts=safe_point.get("created_at"),
                event_id=safe_point.get("source_event_id"),
                evidence=safe_point.get("summary"),
                changed="Created resume cursor for crash recovery.",
                ref=safe_point.get("resume_cursor") or safe_point.get("source_event_id"),
            )
        )
    if latest_artifact:
        rows.append(
            _audit_row(
                kind="artifact",
                label=latest_artifact.get("title")
                or latest_artifact.get("artifact_type")
                or "Artifact",
                status=latest_artifact.get("role") or "",
                ts=latest_artifact.get("created_at"),
                evidence=latest_artifact.get("uri"),
                changed="Produced or claimed final/session artifact.",
                ref=latest_artifact.get("artifact_id") or latest_artifact.get("uri"),
            )
        )
    if memory_review_proposals:
        proposal = memory_review_proposals[-1]
        rows.append(
            _audit_row(
                kind="memory_write",
                label=proposal.get("proposal_id") or "Memory proposal",
                status=proposal.get("status") or "",
                ts=proposal.get("updated_at") or proposal.get("created_at"),
                why=proposal.get("rationale"),
                policy=proposal.get("decision_right") or "review_required",
                evidence=proposal.get("source_trace_id") or proposal.get("source_run_id"),
                changed=", ".join(
                    str(item) for item in proposal.get("applied_memory_ids", []) or []
                ),
                ref=proposal.get("proposal_id"),
            )
        )
    completed = next(
        (event for event in reversed(events) if _event_type(event) == "completed"), None
    )
    if completed is not None:
        payload = _event_payload(completed)
        rows.append(
            _audit_row(
                kind="final_output",
                label="Final output",
                status="completed",
                ts=_event_value(completed, "ts", ""),
                event_id=_event_value(completed, "event_id", None),
                evidence=payload.get("text"),
                changed="Returned final assistant output.",
                ref=_event_value(completed, "event_id", None),
            )
        )
    return rows[-8:]


def _latest_safe_point(
    *,
    checkpoints: list[Any],
    resume_points: list[dict[str, Any]],
    events: list[Any],
) -> dict[str, Any] | None:
    if checkpoints:
        checkpoint = checkpoints[0]
        if not isinstance(checkpoint, dict):
            checkpoint = checkpoint.model_dump(mode="json")
        return {
            "kind": str(checkpoint.get("checkpoint_type") or "checkpoint"),
            "summary": _truncate(
                str(checkpoint.get("summary_text") or "Checkpoint recorded."), 120
            ),
            "created_at": checkpoint.get("created_at"),
            "resume_cursor": checkpoint.get("resume_cursor"),
            "source_event_id": checkpoint.get("event_id"),
        }
    if resume_points:
        point = resume_points[0]
        return {
            "kind": str(point.get("checkpoint_type") or point.get("type") or "resume_point"),
            "summary": _truncate(str(point.get("summary_text") or "Resume point recorded."), 120),
            "created_at": point.get("ts") or point.get("created_at"),
            "resume_cursor": point.get("resume_cursor"),
            "source_event_id": point.get("event_id"),
        }
    for event in reversed(events):
        if _event_type(event) not in {"session_checkpoint", "approval_required", "completed"}:
            continue
        payload = _event_payload(event)
        return {
            "kind": str(payload.get("checkpoint_type") or _event_type(event)),
            "summary": _truncate(
                str(
                    payload.get("summary_text")
                    or payload.get("reason")
                    or payload.get("text")
                    or "Resume point recorded."
                ),
                120,
            ),
            "created_at": _event_value(event, "ts", ""),
            "resume_cursor": payload.get("resume_cursor") or payload.get("request_id"),
            "source_event_id": _event_value(event, "event_id", None),
        }
    return None


def agent_health_snapshot_payload(
    services: ServeServices,
    background_session: BackgroundSessionRecord,
    *,
    events: list[Any] | None = None,
    checkpoints: list[Any] | None = None,
    artifacts: list[Any] | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    inspection: dict[str, Any] | None = None,
    resume_points: list[dict[str, Any]] | None = None,
    memory_review_proposals: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Derive an operator-facing health snapshot from local runtime telemetry."""

    session_id = background_session.session_id
    session_store = SessionStore(services.event_log)
    bg_store = (
        BackgroundSessionStore(services.settings.paths.db_path)
        if checkpoints is None or artifacts is None
        else None
    )

    if events is None:
        events = session_store.list_events(session_id, limit=500)
    if checkpoints is None:
        assert bg_store is not None
        checkpoints = [
            row.model_dump(mode="json") for row in bg_store.list_checkpoints(session_id, limit=20)
        ]
    if artifacts is None:
        assert bg_store is not None
        artifacts = [
            row.model_dump(mode="json") for row in bg_store.list_artifacts(session_id, limit=50)
        ]
    if resume_points is None:
        resume_points = session_store.list_resume_points(session_id, limit=8)
    if tool_calls is None:
        tool_calls = [
            serialize_tool_call(row)
            for row in services.observation_store.list_tool_calls(limit=120, session_id=session_id)
        ]
    if inspection is None:
        inspection = _session_inspection_payload(events)
    if memory_review_proposals is None:
        memory_review_proposals = [
            row.to_dict()
            for row in MemoryReviewQueueStore(
                services.settings.paths.db_path,
                event_log=services.event_log,
            ).list(source_run_id=session_id, limit=25)
        ]

    inspection_counts = inspection.get("counts", {}) if isinstance(inspection, dict) else {}
    usage_budget = _usage_budget(events)
    current = now or datetime.now(timezone.utc)
    status = str(background_session.status or "")
    flags: list[dict[str, str]] = []

    if status == "failed":
        flags.append(
            _health_flag(
                "failed",
                "Failed",
                "critical",
                background_session.last_error or "The worker reported a terminal failure.",
            )
        )
    elif status == "recovering":
        flags.append(
            _health_flag(
                "recovering",
                "Recovering",
                "warning",
                "The worker is retrying after an interruption or failure.",
            )
        )
    elif status == "awaiting_approval" or background_session.approval_request_id:
        flags.append(
            _health_flag(
                "awaiting_approval",
                "Waiting on approval",
                "warning",
                background_session.approval_request_id
                or "A policy gate is blocking further execution.",
            )
        )
    elif status == "paused":
        flags.append(_health_flag("paused", "Paused", "info", "The operator paused this session."))

    heartbeat_at = parse_iso_ts(background_session.last_heartbeat_at)
    if status in ACTIVE_AGENT_HEALTH_STATUSES:
        if heartbeat_at is None:
            flags.append(
                _health_flag(
                    "missing_heartbeat",
                    "Missing heartbeat",
                    "warning",
                    "No worker heartbeat has been recorded for this active session.",
                )
            )
        elif current - heartbeat_at > timedelta(minutes=10):
            age_minutes = int((current - heartbeat_at).total_seconds() // 60)
            flags.append(
                _health_flag(
                    "stale_heartbeat",
                    "Stale heartbeat",
                    "warning",
                    f"Last heartbeat was {age_minutes} minutes ago.",
                )
            )

    loop_warning_count = int(inspection_counts.get("loop_warning_count") or 0)
    if loop_warning_count:
        latest_loop = (
            (inspection.get("loop_warnings") or [])[-1] if isinstance(inspection, dict) else {}
        )
        payload = latest_loop.get("payload", {}) if isinstance(latest_loop, dict) else {}
        loop_status = str(payload.get("status") or "").lower() if isinstance(payload, dict) else ""
        flags.append(
            _health_flag(
                "loop_warning",
                "Loop risk",
                "critical" if loop_status == "blocked" else "warning",
                str(
                    payload.get("reason")
                    or payload.get("signal")
                    or f"{loop_warning_count} loop warning(s) observed."
                )
                if isinstance(payload, dict)
                else f"{loop_warning_count} loop warning(s) observed.",
            )
        )
    progress_counts: dict[str, int] = {}
    for event in events[-80:]:
        signature = _progress_signature(event)
        if signature is None:
            continue
        progress_counts[signature] = progress_counts.get(signature, 0) + 1
    repeated_progress = {
        signature: count for signature, count in progress_counts.items() if count >= 3
    }
    if repeated_progress:
        signature, count = sorted(
            repeated_progress.items(),
            key=lambda item: (-item[1], item[0]),
        )[0]
        flags.append(
            _health_flag(
                "repeated_plan",
                "Repeated plan",
                "warning",
                f"Similar plan/progress text repeated {count} times: {_truncate(signature, 90)}.",
            )
        )

    bad_transport_events = []
    if isinstance(inspection, dict):
        for row in inspection.get("transport_diagnostics") or []:
            payload = row.get("payload", {}) if isinstance(row, dict) else {}
            transport_status = str(payload.get("status") or "").strip().lower()
            if transport_status not in HEALTHY_TRANSPORT_STATUSES:
                bad_transport_events.append(payload)
    if bad_transport_events:
        latest_transport = bad_transport_events[-1]
        flags.append(
            _health_flag(
                "provider_degraded",
                "Provider degraded",
                "warning",
                str(
                    latest_transport.get("message")
                    or latest_transport.get("reason")
                    or latest_transport.get("status")
                    or "Transport diagnostics reported degraded provider behavior."
                ),
            )
        )

    context_warning_count = int(inspection_counts.get("compaction_warning_count") or 0)
    if context_warning_count:
        flags.append(
            _health_flag(
                "context_pressure",
                "Context pressure",
                "info" if context_warning_count < 3 else "warning",
                f"{context_warning_count} context warning or compaction event(s) observed.",
            )
        )
    context_usage_pct = usage_budget.get("context_usage_pct")
    if isinstance(context_usage_pct, int | float) and context_usage_pct >= 90:
        flags.append(
            _health_flag(
                "context_budget_pressure",
                "Context budget pressure",
                "critical" if context_usage_pct >= 97 else "warning",
                f"Context usage is at {round(float(context_usage_pct), 1)}%.",
            )
        )
    total_tokens = int(usage_budget.get("total_tokens") or 0)
    if total_tokens >= 100_000:
        flags.append(
            _health_flag(
                "token_burn",
                "Token burn",
                "warning",
                f"Recent usage reports total {total_tokens:,} tokens.",
            )
        )
    cost_usd = usage_budget.get("cost_usd")
    if isinstance(cost_usd, int | float) and cost_usd >= 5.0:
        flags.append(
            _health_flag(
                "cost_burn",
                "Cost burn",
                "warning",
                f"Recent usage reports about ${float(cost_usd):.2f}.",
            )
        )

    failed_tool_calls = [row for row in tool_calls if _tool_status(row) in FAILED_TOOL_STATUSES]
    failed_by_tool: dict[str, int] = {}
    for row in failed_tool_calls:
        name = _tool_name(row) or "tool"
        failed_by_tool[name] = failed_by_tool.get(name, 0) + 1
    if failed_tool_calls:
        failed_names = ", ".join(sorted(failed_by_tool)[:3])
        flags.append(
            _health_flag(
                "tool_failures",
                "Tool failures",
                "critical" if len(failed_tool_calls) >= 3 else "warning",
                f"{len(failed_tool_calls)} failed tool call(s): {failed_names}.",
            )
        )
    repeated_tool_failures = {name: count for name, count in failed_by_tool.items() if count >= 2}
    if repeated_tool_failures:
        name, count = sorted(repeated_tool_failures.items(), key=lambda item: (-item[1], item[0]))[
            0
        ]
        flags.append(
            _health_flag(
                "repeated_failed_tool",
                "Repeated failed tool",
                "critical" if count >= 3 else "warning",
                f"{name} failed {count} times in the recent tool window.",
            )
        )

    ordered_tool_latencies = [
        int(latency)
        for row in sorted(
            tool_calls,
            key=lambda item: (str(item.get("created_at") or ""), str(item.get("id") or "")),
        )
        if (latency := _coerce_number(row.get("latency_ms"))) is not None
    ]
    tool_latencies = ordered_tool_latencies
    max_tool_latency_ms = max(tool_latencies) if tool_latencies else None
    if max_tool_latency_ms is not None and max_tool_latency_ms >= 30_000:
        flags.append(
            _health_flag(
                "slow_tool_latency",
                "Slow tool latency",
                "warning",
                f"Slowest recent tool call took {max_tool_latency_ms}ms.",
            )
        )
    recent_tool_latencies = ordered_tool_latencies[-4:]
    if (
        len(recent_tool_latencies) >= 4
        and recent_tool_latencies[-1] >= 5_000
        and all(
            current > previous
            for previous, current in zip(recent_tool_latencies, recent_tool_latencies[1:])
        )
    ):
        flags.append(
            _health_flag(
                "escalating_tool_latency",
                "Escalating tool latency",
                "warning",
                "Recent tool calls are getting progressively slower.",
            )
        )

    completed_tool_calls = [
        row for row in tool_calls if _tool_status(row) in {"ok", "success", "completed"}
    ]
    has_progress_evidence = bool(checkpoints or artifacts or completed_tool_calls)
    if status in ACTIVE_AGENT_HEALTH_STATUSES and len(events) >= 25 and not has_progress_evidence:
        flags.append(
            _health_flag(
                "no_evidence_progress",
                "No evidence progress",
                "warning",
                "Many runtime events were recorded without checkpoints, artifacts, or completed tools.",  # noqa: E501
            )
        )
    if (
        status not in {"completed", "cancelled"}
        and int(background_session.attempt_count or 0) > 1
        and not has_progress_evidence
    ):
        flags.append(
            _health_flag(
                "no_progress_retry",
                "Retry without progress",
                "warning",
                f"Attempt {background_session.attempt_count} has no checkpoint, artifact, or completed tool evidence.",  # noqa: E501
            )
        )
    if (
        status in ACTIVE_AGENT_HEALTH_STATUSES
        and isinstance(context_usage_pct, int | float)
        and context_usage_pct >= 75
        and len(events) >= 15
        and not has_progress_evidence
    ):
        flags.append(
            _health_flag(
                "context_growth_without_evidence",
                "Context growth without evidence",
                "warning",
                "Context usage is growing without linked checkpoints, artifacts, or completed tools.",  # noqa: E501
            )
        )
    memory_events = [
        _compact_session_event(event) for event in events if "memory" in _event_type(event).lower()
    ][-4:]
    if (
        status in ACTIVE_AGENT_HEALTH_STATUSES
        and int(background_session.top_k or 0) > 0
        and not bool(background_session.metadata.get("no_context"))
        and len(events) >= 8
        and not memory_events
        and not memory_review_proposals
    ):
        flags.append(
            _health_flag(
                "missing_memory_context",
                "Missing memory context",
                "info",
                "No memory reads or write proposals are linked to this active run yet.",
            )
        )

    if (
        background_session.max_retries
        and background_session.attempt_count >= background_session.max_retries
        and status not in {"completed", "cancelled"}
    ):
        flags.append(
            _health_flag(
                "retry_budget",
                "Retry budget exhausted",
                "critical",
                f"Attempt {background_session.attempt_count} of {background_session.max_retries}.",
            )
        )

    expires_at = parse_iso_ts(background_session.expires_at)
    if expires_at is not None and status in ACTIVE_AGENT_HEALTH_STATUSES:
        if expires_at <= current:
            flags.append(
                _health_flag(
                    "expired",
                    "Expired",
                    "warning",
                    "The session expiry time has passed.",
                )
            )
        elif expires_at - current < timedelta(minutes=15):
            flags.append(
                _health_flag(
                    "near_expiry",
                    "Near expiry",
                    "info",
                    "The session is close to its configured expiry time.",
                )
            )

    score = max(
        0,
        100 - sum(HEALTH_FLAG_PENALTY.get(flag["severity"], 0) for flag in flags),
    )
    has_critical = any(flag["severity"] == "critical" for flag in flags)
    has_warning = any(flag["severity"] == "warning" for flag in flags)
    if status in {"failed", "cancelled"} or has_critical:
        tone = "bad"
    elif has_warning:
        tone = "warn"
    elif status in {"queued", "running", "recovering", "awaiting_approval"}:
        tone = "live"
    elif status == "completed":
        tone = "good"
    else:
        tone = "neutral"

    label_by_status = {
        "queued": "Queued",
        "running": "Running",
        "awaiting_approval": "Waiting approval",
        "paused": "Paused",
        "recovering": "Recovering",
        "completed": "Completed",
        "failed": "Failed",
        "cancelled": "Cancelled",
    }
    label = label_by_status.get(status, status.replace("_", " ").title() or "Unknown")
    if has_critical:
        label = "Stuck" if status in ACTIVE_AGENT_HEALTH_STATUSES else label
    elif has_warning and status == "running":
        label = "Needs review"

    latest_event = _event_summary(events[-1] if events else None)
    latest_tool = _tool_summary(tool_calls)
    policy_decision_events = (
        inspection.get("policy_decisions") if isinstance(inspection, dict) else []
    )
    tool_outcome_events = (
        inspection.get("recent_tool_outcomes") if isinstance(inspection, dict) else []
    )
    compaction_events = (
        inspection.get("compaction_warnings") if isinstance(inspection, dict) else []
    )
    loop_warning_events = inspection.get("loop_warnings") if isinstance(inspection, dict) else []
    transport_events = (
        inspection.get("transport_diagnostics") if isinstance(inspection, dict) else []
    )
    latest_policy_decision = _inspection_summary(
        policy_decision_events[-1] if policy_decision_events else None
    )
    latest_tool_outcome = _inspection_summary(
        tool_outcome_events[-1] if tool_outcome_events else None
    )
    safe_point = _latest_safe_point(
        checkpoints=checkpoints,
        resume_points=resume_points,
        events=events,
    )
    latest_artifact = _artifact_summary(artifacts)
    audit_trail = _audit_trail(
        events=events,
        inspection=inspection,
        memory_review_proposals=memory_review_proposals,
        latest_tool=latest_tool,
        latest_artifact=latest_artifact,
        safe_point=safe_point,
    )
    can_resume = status in RESUMABLE_AGENT_HEALTH_STATUSES
    can_branch = safe_point is not None

    if status == "awaiting_approval" or background_session.approval_request_id:
        recovery_hint = "Review the approval request to unblock the next action."
    elif has_critical and can_branch:
        recovery_hint = "Resume or branch from the latest safe point before retrying."
    elif has_critical:
        recovery_hint = "Inspect diagnostics, narrow the task, then retry from the run detail."
    elif status == "failed" and can_resume:
        recovery_hint = "Resume the session after reviewing the failure context."
    elif status == "completed":
        recovery_hint = "Review artifacts and final output."
    elif status == "cancelled":
        recovery_hint = "Start a new run or branch from a recorded safe point."
    elif status == "paused":
        recovery_hint = "Resume when the operator is ready to continue."
    else:
        recovery_hint = "Session is progressing within current guardrails."

    if flags:
        summary = flags[0].get("detail") or flags[0]["label"]
    elif latest_event:
        summary = f"Last event: {latest_event['summary']}"
    else:
        summary = "No runtime events have been recorded yet."

    warning_rows = [
        {
            "code": flag["code"],
            "severity": flag["severity"],
            "summary": flag.get("detail") or flag["label"],
            "source": "health",
        }
        for flag in flags
    ]
    memory_spaces = _memory_spaces(
        background_session,
        memory_review_proposals=memory_review_proposals,
        memory_events=memory_events,
    )
    memory_timestamp = _latest_memory_timestamp(
        memory_review_proposals,
        fallback=background_session.updated_at or background_session.created_at,
    )
    health_policy = background_session.metadata.get("health_policy")
    if not isinstance(health_policy, dict):
        health_policy = {}
    health_policy_enforcement = background_session.metadata.get("health_policy_enforcement")
    if not isinstance(health_policy_enforcement, dict):
        health_policy_enforcement = {}

    return {
        "session_id": session_id,
        "status": status,
        "tone": tone,
        "score": score,
        "label": label,
        "summary": summary,
        "risk_flags": flags,
        "last_event": latest_event,
        "last_tool": latest_tool,
        "audit_trail": audit_trail,
        "warnings": warning_rows,
        "approvals": {
            "waiting": status == "awaiting_approval"
            or bool(background_session.approval_request_id),
            "pending_request_id": background_session.approval_request_id,
            "policy_decision_count": int(inspection_counts.get("policy_decision_count") or 0),
            "last_policy_decision": latest_policy_decision,
        },
        "evidence": {
            "latest_checkpoint": safe_point,
            "latest_artifact": latest_artifact,
            "recent_tool_outcome": latest_tool_outcome,
            "last_output": _truncate(background_session.last_output, 160),
        },
        "memory": {
            "scope": "session",
            "proposals": len(memory_review_proposals),
            "recent_events": memory_events,
            "spaces": memory_spaces,
            "provenance": {
                "source_run_id": session_id,
                "store": "memory_review_queue",
                "timestamp": memory_timestamp,
                "confidence": memory_spaces[-1].get("avg_confidence"),
                "rollback": memory_spaces[-1].get("rollback"),
            },
        },
        "budget": {
            "events": len(events),
            "tool_calls": len(tool_calls),
            "failed_tool_calls": len(failed_tool_calls),
            "max_tool_latency_ms": max_tool_latency_ms,
            "loop_warnings": loop_warning_count,
            "context_warnings": context_warning_count,
            "transport_diagnostics": int(inspection_counts.get("transport_diagnostic_count") or 0),
            "input_tokens": usage_budget["input_tokens"],
            "output_tokens": usage_budget["output_tokens"],
            "cache_read_tokens": usage_budget["cache_read_tokens"],
            "cache_creation_tokens": usage_budget["cache_creation_tokens"],
            "total_tokens": usage_budget["total_tokens"],
            "cost_usd": usage_budget["cost_usd"],
            "context_usage_pct": usage_budget["context_usage_pct"],
            "context_tokens_used": usage_budget["context_tokens_used"],
            "context_budget_tokens": usage_budget["context_budget_tokens"],
        },
        "audit": {
            "events": len(events),
            "tool_calls": len(tool_calls),
            "policy_decisions": int(inspection_counts.get("policy_decision_count") or 0),
            "checkpoints": len(checkpoints),
            "artifacts": len(artifacts),
            "memory_proposals": len(memory_review_proposals),
            "warning_events": len(compaction_events)
            + len(loop_warning_events)
            + len(transport_events),
        },
        "policy": {
            "health": health_policy,
            "enforcement": health_policy_enforcement,
        },
        "recovery": {
            "can_resume": can_resume,
            "can_branch": can_branch,
            "can_cancel": status in ACTIVE_AGENT_HEALTH_STATUSES,
            "hint": recovery_hint,
            "safe_point": safe_point,
            "approval_request_id": background_session.approval_request_id,
        },
    }


def background_session_payload(
    services: ServeServices,
    background_session: BackgroundSessionRecord,
    *,
    bg_store: BackgroundSessionStore | None = None,
) -> dict[str, Any]:
    store = bg_store or BackgroundSessionStore(services.settings.paths.db_path)
    session_store = SessionStore(services.event_log)
    events = session_store.list_events(background_session.session_id, limit=500)
    checkpoints = [
        row.model_dump(mode="json")
        for row in store.list_checkpoints(background_session.session_id, limit=20)
    ]
    artifacts = [
        row.model_dump(mode="json")
        for row in store.list_artifacts(background_session.session_id, limit=50)
    ]
    resume_points = session_store.list_resume_points(background_session.session_id, limit=8)
    tool_calls = [
        serialize_tool_call(row)
        for row in services.observation_store.list_tool_calls(
            limit=120,
            session_id=background_session.session_id,
        )
    ]
    payload = background_session.model_dump(mode="json")
    payload["health"] = agent_health_snapshot_payload(
        services,
        background_session,
        events=events,
        checkpoints=checkpoints,
        artifacts=artifacts,
        tool_calls=tool_calls,
        resume_points=resume_points,
        memory_review_proposals=[
            row.to_dict()
            for row in MemoryReviewQueueStore(
                services.settings.paths.db_path,
                event_log=services.event_log,
            ).list(source_run_id=background_session.session_id, limit=25)
        ],
    )
    return payload


def _recent_memory_updates(services: ServeServices, *, limit: int = 4) -> list[dict[str, Any]]:
    store = memory_store(services.settings, event_log=services.event_log)
    if store is None:
        return []
    rows = store.ltm_list(sort="updated", limit=limit)
    return [
        {
            "memory_id": row.memory_id,
            "title": _truncate(row.content, 56),
            "summary": _truncate(row.content, 120),
            "updated_at": row.updated_at,
            "status": row.status,
            "pinned": row.pinned,
        }
        for row in rows
    ]


def _fresh_capture_items(services: ServeServices, *, limit: int = 5) -> list[dict[str, Any]]:
    rows = services.event_log.list_events(limit=40)
    capture_markers = ("ingest", "note", "clip", "capture", "meet", "wiki")
    items: list[dict[str, Any]] = []
    for row in rows:
        event_type = str(row.get("event_type") or row.get("type") or "").lower()
        if not any(marker in event_type for marker in capture_markers):
            continue
        outputs = row.get("outputs_json") if isinstance(row, dict) else None
        items.append(
            {
                "event_type": event_type,
                "summary": _truncate(str(outputs or event_type), 120),
                "ts": row.get("ts") or row.get("timestamp"),
            }
        )
        if len(items) >= limit:
            break
    return items


def _workflow_automation_due(record: Any) -> bool:
    if str(getattr(record, "status", "") or "").lower() != "active":
        return False
    next_run_at = parse_iso_ts(getattr(record, "next_run_at", None))
    if next_run_at is None:
        return False
    return next_run_at <= datetime.now(timezone.utc)


def workflow_automation_payload(record: Any) -> dict[str, Any]:
    schedule = str(getattr(record, "schedule", "") or "")
    project_id = getattr(record, "project_id", None)
    if schedule.startswith("interval:"):
        schedule_kind = "interval"
    elif schedule.startswith("cron:"):
        schedule_kind = "cron"
    else:
        schedule_kind = "unknown"
    return {
        **record.to_dict(),
        "due": _workflow_automation_due(record),
        "source": f"project:{project_id}" if project_id else schedule,
        "schedule_kind": schedule_kind,
    }


def _integration_intervention_items(
    services: ServeServices, *, limit: int = 5
) -> list[dict[str, Any]]:
    store = integration_store(services.settings)
    items: list[dict[str, Any]] = []
    for record in store.list(limit=50):
        payload = automation_payload(store, record, include_runs=False, run_limit=5)
        failures = int(payload.get("recent_failure_count") or 0)
        if failures <= 0:
            continue
        items.append(
            {
                "integration_id": payload.get("integration_id"),
                "name": payload.get("name"),
                "kind": payload.get("integration_type"),
                "status": payload.get("latest_run_status"),
                "summary": f"{failures} recent failure(s) need attention.",
            }
        )
        if len(items) >= limit:
            break
    return items


def _workflow_intervention_items(
    services: ServeServices, *, limit: int = 5
) -> list[dict[str, Any]]:
    store = WorkflowAutomationStore(services.settings.paths.state_dir)
    items: list[dict[str, Any]] = []
    for record in store.list(status="active", limit=max(1, limit) * 4):
        payload = workflow_automation_payload(record)
        if not payload.get("due"):
            continue
        items.append(
            {
                "automation_id": payload.get("automation_id"),
                "name": payload.get("name"),
                "kind": "workflow_automation",
                "status": "attention",
                "summary": "Due now and ready to materialize into a task.",
                "source": payload.get("source"),
                "next_run_at": payload.get("next_run_at"),
            }
        )
        if len(items) >= limit:
            break
    return items


def _intervention_items(services: ServeServices, *, limit: int = 5) -> list[dict[str, Any]]:
    items = _workflow_intervention_items(services, limit=limit)
    if len(items) >= limit:
        return items[:limit]
    items.extend(_integration_intervention_items(services, limit=limit - len(items)))
    return items[:limit]


def cognition_summary_payload(services: ServeServices) -> dict[str, Any]:
    try:
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.contracts import LayerID, layer_metadata
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {"enabled": False, "layers": [], "current": {}, "trace": []}

    stack = build_stack(services.settings.paths.antahkarana_db_path)
    health = stack.health()
    layer_health = health.get("layer_health", {})

    handlers: dict[str, Any] = {}
    for layer_id in stack.registered_layers:
        handlers[layer_id.value] = stack.get_handler(layer_id)

    active_goals: list[dict[str, Any]] = []
    sankalpa = handlers.get(LayerID.SANKALPA.value)
    if sankalpa is not None and hasattr(sankalpa, "active_goals"):
        try:
            active_goals = [
                {
                    "id": goal.id,
                    "title": goal.title,
                    "priority": goal.priority,
                    "progress": goal.progress,
                    "status": goal.status,
                }
                for goal in sankalpa.active_goals()[:6]
            ]
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            active_goals = []

    pending_actions: list[dict[str, Any]] = []
    regrets: list[dict[str, Any]] = []
    karma = handlers.get(LayerID.KARMA.value)
    if karma is not None:
        if hasattr(karma, "get_pending_actions"):
            try:
                pending_actions = [
                    {
                        "id": row.id,
                        "description": row.description,
                        "status": row.status,
                        "due_date": row.due_date,
                        "goal_id": row.goal_id,
                        "source": row.source,
                    }
                    for row in karma.get_pending_actions(limit=6)
                ]
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pending_actions = []
        if hasattr(karma, "get_regrets"):
            try:
                regrets = [
                    {
                        "action_id": row.action_id,
                        "lesson": row.lesson,
                        "input_summary": row.input_summary,
                        "created_at": row.created_at.isoformat(),
                    }
                    for row in karma.get_regrets(limit=5)
                ]
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                regrets = []

    identity: dict[str, Any] = {}
    ahamkara = handlers.get(LayerID.AHAMKARA.value)
    if ahamkara is not None and hasattr(ahamkara, "self_model"):
        model = getattr(ahamkara, "self_model", None)
        if model is not None:
            identity = {
                "name": getattr(model, "name", ""),
                "roles": [
                    getattr(role, "name", "")
                    for role in getattr(model, "roles", [])
                    if getattr(role, "active", True)
                ],
                "themes": list(getattr(model, "current_themes", []) or []),
                "values": list(getattr(model, "values", []) or []),
                "constraints": list(getattr(model, "constraints", []) or []),
            }

    dhyana = handlers.get(LayerID.DHYANA.value)
    focus_mode = {}
    if dhyana is not None and hasattr(dhyana, "health"):
        try:
            focus_mode = dhyana.health()
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            focus_mode = {}

    atman = handlers.get(LayerID.ATMAN.value)
    reflection = {}
    if atman is not None and hasattr(atman, "report"):
        try:
            reflection = atman.report().to_dict()
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            reflection = {}

    latest_events = services.event_log.list_events(limit=200)
    latest_antahkarana = next(
        (
            row
            for row in latest_events
            if str(row.get("event_type") or row.get("type") or "") == "antahkarana"
        ),
        None,
    )
    current = antahkarana_ui_summary(
        (latest_antahkarana or {}).get("outputs_json") or (latest_antahkarana or {}).get("payload")
    )
    if current is None and latest_antahkarana is not None:
        current = antahkarana_ui_summary(latest_antahkarana.get("payload"))
    if current is None:
        current = {
            "cognition_summary": {
                "headline": "No recent cognitive run",
                "confidence": 0.0,
                "blocked": False,
                "uncertainty": 1.0,
            },
            "active_goal_ids": [goal["id"] for goal in active_goals],
            "focus_state": {},
            "guardrail_status": {"state": "clear", "reason": ""},
            "memory_effects": {},
            "next_actions": _forward_pending_action_descriptions(pending_actions, limit=3),
            "uncertainty": float(reflection.get("uncertainty", 1.0) or 1.0),
            "layer_highlights": {"identity": "", "themes": identity.get("themes", [])},
        }

    trace_rows: list[dict[str, Any]] = []
    trace_id = str(current.get("trace_id") or "")
    if trace_id:
        try:
            trace_rows = stack.get_trace(trace_id)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            trace_rows = []

    recent_by_layer: dict[str, list[dict[str, Any]]] = {}
    for row in trace_rows:
        layer = str(row.get("layer") or row.get("target") or "")
        if not layer:
            continue
        recent_by_layer.setdefault(layer, []).append(row)

    layers = []
    layer_catalog: dict[str, dict[str, str]] = {}
    for layer_id in [
        "prana",
        "indriya",
        "dhyana",
        "manas",
        "ahamkara",
        "sankalpa",
        "buddhi",
        "viveka",
        "sabha",
        "karma",
        "chitta",
        "atman",
        "bhava_monitor",
    ]:
        metadata = layer_metadata(layer_id)
        copy = LAYER_COPY[layer_id]
        catalog_entry = {
            **metadata,
            "label": copy["label"],
            "influence": copy["influence"],
        }
        layer_catalog[layer_id] = catalog_entry
        layers.append(
            {
                "id": layer_id,
                "name": metadata["display_name"],
                "display_name": metadata["display_name"],
                "source_status": metadata["source_status"],
                "runtime_responsibility": metadata["runtime_responsibility"],
                "label": copy["label"],
                "influence": copy["influence"],
                "health": layer_health.get(layer_id, {}),
                "recent_events": recent_by_layer.get(layer_id, [])[:4],
            }
        )

    return {
        "enabled": True,
        "registered_layers": health.get("registered_layers", []),
        "current": current,
        "identity": identity,
        "active_goals": active_goals,
        "pending_actions": pending_actions,
        "regrets": regrets,
        "focus_mode": focus_mode,
        "reflection": reflection,
        "layers": layers,
        "layer_catalog": layer_catalog,
        "trace": trace_rows[:24],
    }


def session_detail_payload(services: ServeServices, session_id: str) -> dict[str, Any]:
    from brain.serve.chat_runtime import active_chat_turn_payload

    session_store = SessionStore(services.event_log)
    session = session_store.load(session_id)
    events = session_store.list_events(session_id, limit=500)
    bg_store = BackgroundSessionStore(services.settings.paths.db_path)
    background_session = bg_store.get(session_id)
    checkpoints = (
        [row.model_dump(mode="json") for row in bg_store.list_checkpoints(session_id, limit=50)]
        if background_session is not None
        else [
            {
                "event_id": event.event_id,
                "session_id": event.session_id,
                "created_at": event.ts,
                **event.payload,
            }
            for event in events
            if event.type == "session_checkpoint" and isinstance(event.payload, dict)
        ]
    )
    background_artifacts = (
        [row.model_dump(mode="json") for row in bg_store.list_artifacts(session_id, limit=100)]
        if background_session is not None
        else []
    )
    resume_points = session_store.list_resume_points(session_id, limit=20)
    subagents = SubAgentStore(services.settings.paths.db_path).list(
        parent_session_id=session_id,
        limit=50,
    )
    memory_review_proposals = (
        [
            row.to_dict()
            for row in MemoryReviewQueueStore(
                services.settings.paths.db_path,
                event_log=services.event_log,
            ).list(source_run_id=session_id, limit=25)
        ]
        if background_session is not None
        else []
    )
    tool_calls = [
        serialize_tool_call(row)
        for row in services.observation_store.list_tool_calls(limit=200, session_id=session_id)
    ]
    completed_turns = _completed_turns_with_traces(events)
    completed_index = 0
    messages: list[dict[str, Any]] = []
    for item in session.messages:
        metadata = dict(item.metadata)
        if item.role == "assistant" and completed_index < len(completed_turns):
            turn_payload = completed_turns[completed_index]
            metadata["turn_summary"] = {
                key: value
                for key, value in turn_payload.items()
                if key not in {"session_id", "text"}
            }
            completed_text = str(turn_payload.get("text") or "").strip()
            content = item.content if str(item.content or "").strip() else completed_text
            completed_index += 1
        else:
            content = item.content
        messages.append(
            {
                "role": item.role,
                "content": content,
                "created_at": item.timestamp,
                "timestamp": item.timestamp,
                "tokens_estimate": item.tokens_estimate,
                "metadata": metadata,
            }
        )

    # Some completed turns can exist without a persisted assistant chat row
    # (for example, when the finalizer fails after the stream completed).
    # Synthesize those assistant messages so the UI still has a user-visible reply.
    for turn_payload in completed_turns[completed_index:]:
        content = str(turn_payload.get("text") or "").strip()
        if not content:
            continue
        messages.append(
            {
                "role": "assistant",
                "content": content,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "tokens_estimate": None,
                "metadata": {
                    "synthetic_from_completed": True,
                    "turn_summary": {
                        key: value
                        for key, value in turn_payload.items()
                        if key not in {"session_id", "text"}
                    },
                },
            }
        )
    cognition = antahkarana_ui_summary(_latest_antahkarana_event(events))
    inspection = _session_inspection_payload(events)
    inspection_counts = inspection["counts"]
    quota_policy = QuotaPolicy.model_validate(
        services.settings.runtime.quota.model_dump(mode="python")
    )
    quota_ledger = QuotaLedger.from_events(events, session_id=session_id)
    quota_decision = QuotaManager(quota_policy).evaluate(
        quota_ledger,
        stage="session_detail",
    )
    health = (
        agent_health_snapshot_payload(
            services,
            background_session,
            events=events,
            checkpoints=checkpoints,
            artifacts=background_artifacts,
            tool_calls=tool_calls,
            inspection=inspection,
            resume_points=resume_points,
            memory_review_proposals=memory_review_proposals,
        )
        if background_session is not None
        else None
    )
    channel = (
        background_session_channel_projection(background_session, events)
        if background_session is not None
        else None
    )
    return {
        "session": session.metadata.to_dict(),
        "background_session": (
            background_session.model_dump(mode="json") if background_session is not None else None
        ),
        "active_turn": active_chat_turn_payload(session_id),
        "checkpoints": checkpoints,
        "background_artifacts": background_artifacts,
        "resume_points": resume_points,
        "subagents": subagents,
        "memory_review_proposals": memory_review_proposals,
        "messages": messages,
        "events": [
            {
                "event_id": event.event_id,
                "session_id": event.session_id,
                "ts": event.ts,
                "type": event.type,
                "payload": event.payload,
            }
            for event in events
        ],
        "tool_calls": tool_calls,
        "channel": channel,
        "cognition": cognition,
        "inspection": inspection,
        "quota": {
            "policy": quota_policy.model_dump(mode="json", exclude_none=True),
            "ledger": quota_ledger.model_dump(mode="json", exclude_none=True),
            "budget": quota_ledger.budget_payload(quota_policy),
            "decision": quota_decision.to_payload(),
        },
        "health": health,
        "stats": {
            "message_count": len(messages),
            "event_count": len(events),
            "tool_call_count": len(tool_calls),
            "tool_outcome_count": inspection_counts["tool_outcome_count"],
            "policy_decision_count": inspection_counts["policy_decision_count"],
            "context_warning_count": inspection_counts["context_warning_count"],
            "context_compaction_count": inspection_counts["context_compaction_count"],
            "transport_diagnostic_count": inspection_counts["transport_diagnostic_count"],
            "loop_warning_count": inspection_counts["loop_warning_count"],
        },
    }


def ui_bootstrap_payload(services: ServeServices, auth_token: str | None) -> dict[str, Any]:
    from brain.runtime.provider_diagnostics import provider_matrix_payload
    from brain.runtime.readiness import collect_cli_readiness

    readiness = collect_cli_readiness()
    schema_hash = hashlib.sha256(
        json.dumps(services.schema_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    providers = provider_matrix_payload(chat_only=True)["providers"]
    workflow_store = WorkflowAutomationStore(services.settings.paths.state_dir)
    session_automation_store = BackgroundSessionAutomationStore(services.settings.paths.state_dir)
    return {
        "service": {
            "name": "sb-serve",
            "schema_version": services.schema_payload.get("schema_version"),
            "schema_hash": schema_hash,
            "root_command": services.schema_payload.get("root_command"),
            "state_dir": str(services.settings.paths.state_dir),
            "auth_required": bool(auth_token),
            "approvals_enforced": bool(services.enforce_approvals),
        },
        "schema": {
            "command_count": int(services.schema_payload.get("stats", {}).get("total", 0) or 0),
            "group_count": int(services.schema_payload.get("stats", {}).get("groups", 0) or 0),
        },
        "readiness": {
            "config_present": readiness.config_present,
            "vault_exists": readiness.vault_exists,
            "vault_doc_count": readiness.vault_doc_count,
            "promoted_knowledge_ready": readiness.promoted_knowledge_ready,
            "promoted_knowledge_count": readiness.promoted_knowledge_count,
            "context_index_ready": readiness.context_index_ready,
            "context_item_count": readiness.context_item_count,
            "recent_session_count": readiness.recent_session_count,
            "recent_session_ids": list(readiness.recent_session_ids),
            "first_run": readiness.first_run,
        },
        "runtime": {
            "default_provider": str(services.settings.chat.default_provider),
            "default_profile": str(services.settings.agents.default_profile),
            "providers": providers,
            "agent_profiles": agent_profiles_payload(services.settings),
            "permission_modes": [
                "ask",
                "plan",
                "auto_edit",
                "bypass",
                "read_only",
                "safe",
                "full",
            ],
            "approval_modes": ["read_only", "safe", "full"],
            "web_modes": ["on", "off", "auto"],
            "think_levels": ["off", "low", "medium", "high"],
        },
        "counts": {
            "pending_approvals": pending_approval_count(services),
            "workflow_automations": len(workflow_store.list(limit=1000)),
            "session_automations": len(session_automation_store.list(limit=1000)),
        },
        "feature_flags": {
            "memory_enabled": bool(services.settings.memory.enabled),
            "antahkarana_enabled": True,
            "command_runner_enabled": True,
            "operations_enabled": True,
        },
    }


def home_summary_payload(services: ServeServices, auth_token: str | None) -> dict[str, Any]:
    session_store = SessionStore(services.event_log)
    recent_sessions = [
        row.to_dict() for row in session_store.list_session_overviews(limit=8, max_chars=120)
    ]
    recent_runs = services.trace_store.list(limit=8)
    recent_events = services.event_log.list_events(limit=12)
    recent_approvals = services.approval_policy.list_requests(status=None, limit=8)
    store = integration_store(services.settings)
    automations = store.list(limit=8)
    workflow_store = WorkflowAutomationStore(services.settings.paths.state_dir)
    workflow_automations = workflow_store.list(limit=1000)
    session_automation_store = BackgroundSessionAutomationStore(services.settings.paths.state_dir)
    session_automations = session_automation_store.list(limit=1000)
    cognition = cognition_summary_payload(services)
    open_loops: list[dict[str, Any]] = []
    vault_path = Path(services.settings.paths.vault)
    if vault_path.exists():
        open_loops = scan_open_loops(vault_path, limit=6)
    recommendations = list(cognition.get("current", {}).get("next_actions", [])[:3])
    if not recommendations and open_loops:
        recommendations = [f"Close loop: {item['text']}" for item in open_loops[:3]]
    interventions = _intervention_items(services, limit=5)
    daily_brief = {
        "headline": recommendations[0] if recommendations else "Review today’s priorities.",
        "summary": " ".join(
            part
            for part in [
                (
                    f"{len(cognition.get('active_goals', []))} active goals."
                    if cognition.get("active_goals")
                    else ""
                ),
                (
                    f"{pending_approval_count(services)} approvals waiting."
                    if pending_approval_count(services)
                    else ""
                ),
                f"{len(open_loops)} open loops detected." if open_loops else "",
                f"{len(interventions)} automation follow-up(s) waiting." if interventions else "",
            ]
            if part
        ).strip(),
    }
    return {
        "counts": {
            "sessions": len(session_store.list_sessions(limit=500)),
            "runs": len(services.trace_store.list(limit=100)),
            "pending_approvals": pending_approval_count(services),
            "automations": len(automations),
            "workflow_automations": len(workflow_automations),
            "session_automations": len(session_automations),
            "memory": memory_counts(services),
        },
        "recent": {
            "sessions": recent_sessions,
            "runs": recent_runs,
            "events": recent_events,
            "approvals": recent_approvals,
        },
        "today": {
            "daily_brief": daily_brief,
            "recommended_actions": recommendations,
            "active_goals": cognition.get("active_goals", []),
            "tensions": cognition.get("regrets", []),
            "open_loops": open_loops,
            "fresh_captures": _fresh_capture_items(services, limit=5),
            "memory_updates": _recent_memory_updates(services, limit=4),
            "interventions": interventions,
            "cognition": cognition.get("current", {}),
        },
        "readiness": ui_bootstrap_payload(services, auth_token)["readiness"],
    }


def integration_due(record: Any) -> bool:
    config = getattr(record, "config", {}) or {}
    try:
        interval = int(config.get("interval_seconds", 300))
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        interval = 300
    interval = max(1, interval)
    last_success = parse_iso_ts(getattr(record, "last_success_at", None))
    if last_success is None:
        return True
    return (datetime.now(timezone.utc) - last_success).total_seconds() >= interval


def integration_source_label(record: Any) -> str:
    config = getattr(record, "config", {}) or {}
    return str(
        config.get("path")
        or config.get("repo")
        or (
            f"{config.get('server')}:{config.get('query') or '*'}"
            if getattr(record, "integration_type", "") == "outlook_mail" and config.get("server")
            else None
        )
        or (
            f"{config.get('account') or '*'}:{config.get('mailbox') or '*'}"
            if getattr(record, "integration_type", "") == "apple_flagged_mail"
            else None
        )
        or (
            f"project:{config.get('project') or '-'}"
            if getattr(record, "integration_type", "") == "apple_next_meeting_context"
            else None
        )
        or (
            f"{config.get('server')}:{config.get('tool')}"
            if config.get("server") and config.get("tool")
            else None
        )
        or config.get("events_path")
        or ""
    )


def integration_runs_summary(
    store,
    integration_id: str,
    *,
    limit: int,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    runs = [row.to_dict() for row in store.list_runs(integration_id, limit=limit)]
    latest = runs[0] if runs else None
    return runs, latest


def automation_payload(
    store,
    record: Any,
    *,
    include_runs: bool = False,
    run_limit: int = 10,
) -> dict[str, Any]:
    config = getattr(record, "config", {}) or {}
    runs, latest = integration_runs_summary(store, record.integration_id, limit=run_limit)
    payload = {
        **record.to_dict(),
        "due": integration_due(record) if getattr(record, "status", "") == "active" else False,
        "source": integration_source_label(record),
        "interval_seconds": int(config.get("interval_seconds", 300) or 300),
        "latest_run": latest,
        "latest_run_status": latest.get("status") if latest else None,
        "run_count": store.count_runs(record.integration_id),
        "recent_failure_count": sum(1 for row in runs if row.get("status") == "failed"),
    }
    if include_runs:
        payload["runs"] = runs
    return payload


def integration_payload(
    store,
    record: Any,
    *,
    include_runs: bool = False,
    run_limit: int = 10,
) -> dict[str, Any]:
    runs, latest = integration_runs_summary(store, record.integration_id, limit=run_limit)
    last_success = parse_iso_ts(getattr(record, "last_success_at", None))
    lag_seconds = None
    if last_success is not None:
        lag_seconds = max(0, int((datetime.now(timezone.utc) - last_success).total_seconds()))
    payload = {
        **record.to_dict(),
        "source": integration_source_label(record),
        "due": integration_due(record) if getattr(record, "status", "") == "active" else False,
        "latest_run": latest,
        "latest_run_status": latest.get("status") if latest else None,
        "lag_seconds": lag_seconds,
        "run_count": store.count_runs(record.integration_id),
        "recent_failure_count": sum(1 for row in runs if row.get("status") == "failed"),
    }
    if include_runs:
        payload["runs"] = runs
    return payload
