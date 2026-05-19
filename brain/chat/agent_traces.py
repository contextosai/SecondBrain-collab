"""Agent-harness trace receipts for interactive chat turns."""

from __future__ import annotations

import re
from contextlib import suppress
from pathlib import Path
from typing import Any

from brain.agent_harness import (
    AgentRunEngine,
    AgentRunnerKind,
    AgentRunStatus,
    AgentRunTrace,
    AgentRunTraceEvent,
    AgentRunTraceStore,
    Checkpoint,
    CheckpointStatus,
    CheckpointType,
    ContextBudget,
    PermissionDecision,
    PermissionDecisionStatus,
    TaskRun,
)
from brain.chat.session_store import SessionEvent, SessionStore
from brain.chat.trace_redaction import (
    sanitize_trace_payload,
    text_receipt,
    trace_event_type,
    trace_event_summary,
)
from brain.agent_harness.trace_verification import build_trace_verification


def _clean_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "_", str(value or "").strip())
    return cleaned.strip("._:-") or "chat_turn"


def chat_turn_trace_id(turn_id: str) -> str:
    """Return the stable agent-harness trace id for one chat turn."""

    return f"trace_chat_{_clean_id(turn_id)}"


def _run_id(turn_id: str) -> str:
    return f"run_chat_{_clean_id(turn_id)}"


def _coerce_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return 0


def _coerce_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return 0.0


def _run_status(
    status: str,
    *,
    approval_request_id: str | None,
    resumed: bool,
) -> AgentRunStatus:
    normalized = str(status or "").strip().lower()
    if normalized == "cancelled":
        return AgentRunStatus.CANCELLED
    if normalized == "failed":
        return AgentRunStatus.FAILED
    if approval_request_id and not resumed:
        return AgentRunStatus.AWAITING_APPROVAL
    if normalized == "running":
        return AgentRunStatus.RUNNING
    return AgentRunStatus.COMPLETED


def _permission_status(outcome: str) -> PermissionDecisionStatus:
    normalized = str(outcome or "").strip().lower()
    if normalized in {"approved", "allow", "allowed", "configured", "observed"}:
        return PermissionDecisionStatus.ALLOW
    if normalized in {"denied", "deny", "blocked"}:
        return PermissionDecisionStatus.DENY
    if normalized in {"approval_required", "pending_approval", "requires_approval"}:
        return PermissionDecisionStatus.REQUIRE_APPROVAL
    return PermissionDecisionStatus.ESCALATE


def _checkpoint_type(value: str) -> CheckpointType:
    normalized = str(value or "").strip().lower()
    if normalized in {"completed", "final"}:
        return CheckpointType.FINAL
    if normalized in {"approval", "approval_required"}:
        return CheckpointType.APPROVAL
    if normalized in {"continuity", "compacted", "context_compacted"}:
        return CheckpointType.CONTINUITY
    if normalized in {"tool", "tool_result", "tool_outcome"}:
        return CheckpointType.TOOL
    return CheckpointType.STATE


def _checkpoint_status(value: str) -> CheckpointStatus:
    normalized = str(value or "").strip().lower()
    if normalized in {"failed", "error"}:
        return CheckpointStatus.FAILED
    if normalized in {"running", "pending", "awaiting_approval", "compacted"}:
        return CheckpointStatus.PENDING
    return CheckpointStatus.READY


def _turn_events(
    session_store: SessionStore,
    *,
    session_id: str,
    turn_id: str,
) -> list[SessionEvent]:
    events = session_store.list_events(session_id, limit=1000)
    matched: list[SessionEvent] = []
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if str(payload.get("turn_id") or "") == turn_id:
            matched.append(event)
    return matched


def _context_budget(
    *,
    run_id: str,
    completed_payload: dict[str, Any],
    events: list[SessionEvent],
) -> ContextBudget:
    input_tokens = _coerce_int(completed_payload.get("input_tokens"))
    output_tokens = _coerce_int(completed_payload.get("output_tokens"))
    tool_events = [
        event for event in events if event.type in {"tool_call", "tool_result", "tool_outcome"}
    ]
    usage_events = [event.payload for event in events if event.type == "usage"]
    max_input_tokens = 0
    max_output_tokens = 0
    for payload in usage_events:
        max_input_tokens = max(max_input_tokens, _coerce_int(payload.get("input_tokens")))
        max_output_tokens = max(max_output_tokens, _coerce_int(payload.get("output_tokens")))
    used_total = input_tokens + output_tokens
    return ContextBudget(
        run_id=run_id,
        max_input_tokens=max(max_input_tokens, input_tokens),
        used_input_tokens=input_tokens,
        max_output_tokens=max(max_output_tokens, output_tokens),
        reserved_output_tokens=output_tokens,
        used_tool_calls=len([event for event in tool_events if event.type == "tool_call"]),
        max_tool_calls=0,
        percent_used=0.0,
        metadata={
            "source": "serve_chat",
            "total_tokens": used_total,
            "cache_read_tokens": _coerce_int(completed_payload.get("cache_read_tokens")),
            "cache_creation_tokens": _coerce_int(completed_payload.get("cache_creation_tokens")),
            "cost_usd": _coerce_float(
                completed_payload.get("cost_usd") or completed_payload.get("estimated_cost_usd")
            ),
        },
    )


def _permission_decisions(
    *,
    run_id: str,
    task_id: str,
    session_state_payload: dict[str, Any],
    events: list[SessionEvent],
) -> list[PermissionDecision]:
    decisions: list[PermissionDecision] = []
    for event in events:
        if event.type != "policy_decision":
            continue
        payload = event.payload if isinstance(event.payload, dict) else {}
        outcome = str(payload.get("outcome") or "")
        status = _permission_status(outcome)
        request_id = str(payload.get("request_id") or "") or None
        decisions.append(
            PermissionDecision(
                decision_id=f"perm_session_{event.event_id}",
                run_id=run_id,
                task_id=task_id,
                action=str(payload.get("tool_name") or payload.get("subject") or "chat_turn"),
                action_class=str(payload.get("subject") or ""),
                action_pattern=str(payload.get("pattern") or ""),
                resource=str(payload.get("tool_name") or ""),
                permission_mode=str(session_state_payload.get("permission_mode") or ""),
                approval_mode=str(session_state_payload.get("approval_mode") or ""),
                decision=status,
                approval_required=status == PermissionDecisionStatus.REQUIRE_APPROVAL,
                request_id=request_id,
                actor="serve_chat",
                reason=str(payload.get("reason") or ""),
                metadata={
                    "source": "session_event",
                    "session_event_id": event.event_id,
                    "policy_path": payload.get("policy_path"),
                    "raw_outcome": outcome,
                },
            )
        )
    return decisions


def _checkpoints(
    *,
    run_id: str,
    events: list[SessionEvent],
) -> list[Checkpoint]:
    checkpoints: list[Checkpoint] = []
    for event in events:
        if event.type not in {"session_checkpoint", "context_compacted"}:
            continue
        payload = event.payload if isinstance(event.payload, dict) else {}
        raw_type = str(payload.get("checkpoint_type") or event.type)
        checkpoints.append(
            Checkpoint(
                checkpoint_id=f"chatcp_{event.event_id}",
                run_id=run_id,
                session_id=event.session_id,
                sequence=len(checkpoints) + 1,
                checkpoint_type=_checkpoint_type(raw_type),
                status=_checkpoint_status(str(payload.get("status") or "")),
                summary=str(
                    payload.get("summary_text")
                    or payload.get("summary")
                    or payload.get("message")
                    or raw_type
                ),
                state=payload,
                resume_cursor=str(payload.get("resume_cursor") or "") or None,
                source_event_id=event.event_id,
                created_at=event.ts,
                metadata={
                    "source": "serve_chat",
                    "session_event_id": event.event_id,
                    "session_event_type": event.type,
                },
            )
        )
    return checkpoints


def _trace_events(
    *,
    run_id: str,
    events: list[SessionEvent],
    checkpoints: list[Checkpoint],
) -> list[AgentRunTraceEvent]:
    checkpoint_by_source = {
        int(row.source_event_id): row.checkpoint_id
        for row in checkpoints
        if row.source_event_id is not None
    }
    trace_events: list[AgentRunTraceEvent] = []
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        sanitized_payload = sanitize_trace_payload(event.type, payload)
        trace_events.append(
            AgentRunTraceEvent(
                event_id=f"evt_session_{event.event_id}",
                event_type=trace_event_type(event.type),
                timestamp=event.ts,
                run_id=run_id,
                session_id=event.session_id,
                checkpoint_id=checkpoint_by_source.get(event.event_id),
                status=str(payload.get("status") or payload.get("outcome") or ""),
                summary=trace_event_summary(event.type, payload),
                payload=sanitized_payload,
            )
        )
    return trace_events


def _evidence_refs(completed_payload: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    for item in completed_payload.get("local_citations") or []:
        if str(item).strip():
            refs.append(str(item).strip())
    for item in completed_payload.get("web_citations") or []:
        if isinstance(item, dict) and str(item.get("url") or "").strip():
            refs.append(str(item.get("url")).strip())
    return list(dict.fromkeys(refs))


def record_chat_turn_trace(
    *,
    state_dir: Path | str,
    session_store: SessionStore,
    session_id: str,
    turn_id: str,
    message: str,
    provider: str,
    model_name: str,
    profile_name: str,
    status: str,
    session_state_payload: dict[str, Any] | None = None,
    completed_payload: dict[str, Any] | None = None,
    error_payload: dict[str, Any] | None = None,
    slash_command: bool = False,
    resumed: bool = False,
) -> str:
    """Persist a best-effort AgentRunTrace for one interactive chat turn."""

    trace_id = chat_turn_trace_id(turn_id)
    with suppress(Exception):
        state_payload = dict(session_state_payload or {})
        completed = dict(completed_payload or {})
        approval_request_id = str(completed.get("approval_request_id") or "") or None
        run_id = _run_id(turn_id)
        task_id = turn_id
        events = _turn_events(session_store, session_id=session_id, turn_id=turn_id)
        budget = _context_budget(run_id=run_id, completed_payload=completed, events=events)
        checkpoints = _checkpoints(run_id=run_id, events=events)
        permission_decisions = _permission_decisions(
            run_id=run_id,
            task_id=task_id,
            session_state_payload=state_payload,
            events=events,
        )
        evidence_refs = _evidence_refs(completed)
        trace_events = _trace_events(run_id=run_id, events=events, checkpoints=checkpoints)
        verification_plan, verification_result = build_trace_verification(
            run_id=run_id,
            task_id=task_id,
            goal=str(message or ""),
            events=trace_events,
            response_present=bool(str(completed.get("text") or "").strip()),
            context_refs=evidence_refs,
            source="serve_chat",
        )
        task_run = TaskRun(
            run_id=run_id,
            task_id=task_id,
            session_id=session_id,
            trace_id=trace_id,
            engine=AgentRunEngine.NATIVE,
            runner_kind=AgentRunnerKind.CHAT,
            status=_run_status(
                status,
                approval_request_id=approval_request_id,
                resumed=resumed,
            ),
            title=str(message or "")[:80],
            goal=str(message or ""),
            provider=provider,
            model=model_name,
            agent_profile=profile_name,
            context_budget=budget,
            verification_plan=verification_plan,
            verification_result=verification_result,
            permission_decisions=permission_decisions,
            checkpoints=checkpoints,
            evidence_refs=evidence_refs,
            error=str((error_payload or {}).get("message") or ""),
            metadata={
                "source": "serve_chat",
                "turn_id": turn_id,
                "slash_command": bool(slash_command),
                "resumed": bool(resumed),
                "approval_request_id": approval_request_id,
                "tools_used": list(completed.get("tools_used") or []),
                "selected_skills": list(completed.get("selected_skills") or []),
                "actual_provider": completed.get("actual_provider"),
                "actual_model": completed.get("actual_model"),
            },
        )
        trace = AgentRunTrace(
            trace_id=trace_id,
            run_id=run_id,
            session_id=session_id,
            task_run=task_run,
            context_budget=budget,
            verification_plan=verification_plan,
            verification_result=verification_result,
            permission_decisions=permission_decisions,
            checkpoints=checkpoints,
            events=trace_events,
            metadata={
                "source": "serve_chat",
                "turn_id": turn_id,
                "session_id": session_id,
                "profile": profile_name,
                "event_count": len(events),
            },
        )
        AgentRunTraceStore(state_dir).put(trace)
    return trace_id


def record_repl_chat_turn_trace(
    *,
    state_dir: Path | str,
    session_id: str,
    turn_id: str,
    message: str,
    provider: str,
    model_name: str,
    result: Any | None = None,
    journal_row: dict[str, Any] | None = None,
    status: str = "completed",
    error: str = "",
) -> str:
    """Persist an AgentRunTrace for one terminal REPL chat turn."""

    trace_id = chat_turn_trace_id(turn_id)
    with suppress(Exception):
        row = dict(journal_row or {})
        run_id = _run_id(turn_id)
        input_tokens = _coerce_int(getattr(result, "input_tokens", row.get("input_tokens", 0)))
        output_tokens = _coerce_int(getattr(result, "output_tokens", row.get("output_tokens", 0)))
        tool_rows = list(row.get("tool_summary_json") or [])
        budget = ContextBudget(
            run_id=run_id,
            max_input_tokens=input_tokens,
            used_input_tokens=input_tokens,
            max_output_tokens=output_tokens,
            reserved_output_tokens=output_tokens,
            used_tool_calls=len([item for item in tool_rows if item.get("status") == "requested"]),
            metadata={
                "source": "terminal_repl",
                "total_tokens": input_tokens + output_tokens,
                "latency_ms": _coerce_int(row.get("latency_ms")),
                "num_llm_calls": _coerce_int(
                    getattr(result, "num_turns", row.get("num_llm_calls", 0))
                ),
                "degraded": bool(getattr(result, "degraded", bool(row.get("degraded")))),
            },
        )
        citations = [
            str(item)
            for item in (getattr(result, "local_citations", []) or [])
            if str(item).strip()
        ]
        web_refs = [
            str(item.get("url"))
            for item in (getattr(result, "web_citations", []) or [])
            if isinstance(item, dict) and str(item.get("url") or "").strip()
        ]
        permission_decisions = [
            PermissionDecision(
                decision_id=f"perm_{_clean_id(turn_id)}_{idx}",
                run_id=run_id,
                task_id=turn_id,
                action=str(tool_name),
                action_class="tool_execution",
                permission_mode="plan",
                decision=PermissionDecisionStatus.DENY,
                approval_required=False,
                actor="terminal_repl",
                reason="Tool call denied by plan mode.",
                metadata={"source": "terminal_repl", "terminal_reason": "permission_denial"},
            )
            for idx, tool_name in enumerate(
                getattr(result, "permission_denials", []) or [], start=1
            )
        ]
        trace_events = [
            AgentRunTraceEvent(
                event_type="chat.turn_started",
                run_id=run_id,
                session_id=session_id,
                status="running",
                summary=message[:500],
                payload={
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "provider": provider,
                    "model": model_name,
                    "surface": "terminal_repl",
                },
            )
        ]
        for idx, item in enumerate(tool_rows, start=1):
            raw_status = str(item.get("status") or "")
            event_type = (
                "chat.tool_called"
                if raw_status == "requested"
                else "chat.tool_failed"
                if raw_status == "failed"
                else "chat.tool_completed"
            )
            trace_events.append(
                AgentRunTraceEvent(
                    event_id=f"evt_repl_{_clean_id(turn_id)}_tool_{idx}",
                    event_type=event_type,
                    run_id=run_id,
                    session_id=session_id,
                    status=raw_status,
                    summary=str(item.get("name") or "tool"),
                    payload={**item, "turn_id": turn_id},
                )
            )
        terminal_status = AgentRunStatus.FAILED if status == "failed" else AgentRunStatus.COMPLETED
        trace_events.append(
            AgentRunTraceEvent(
                event_type="chat.failed"
                if terminal_status == AgentRunStatus.FAILED
                else "chat.completed",
                run_id=run_id,
                session_id=session_id,
                status=terminal_status.value,
                summary=str(error or "final response completed")[:500],
                payload={
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "error": error,
                    **text_receipt(getattr(result, "text", "")),
                    "terminal_reason": str(
                        getattr(result, "terminal_reason", row.get("terminal_reason", "")) or ""
                    ),
                    "latency_ms": _coerce_int(row.get("latency_ms")),
                },
            )
        )
        verification_plan, verification_result = build_trace_verification(
            run_id=run_id,
            task_id=turn_id,
            goal=message,
            events=trace_events,
            response_present=bool(str(getattr(result, "text", "") or "").strip()),
            context_refs=list(dict.fromkeys([*citations, *web_refs])),
            source="terminal_repl",
        )
        task_run = TaskRun(
            run_id=run_id,
            task_id=turn_id,
            session_id=session_id,
            trace_id=trace_id,
            engine=AgentRunEngine.NATIVE,
            runner_kind=AgentRunnerKind.CHAT,
            status=terminal_status,
            title=message[:80],
            goal=message,
            provider=provider,
            model=model_name,
            context_budget=budget,
            verification_plan=verification_plan,
            verification_result=verification_result,
            permission_decisions=permission_decisions,
            evidence_refs=list(dict.fromkeys([*citations, *web_refs])),
            error=error,
            metadata={
                "source": "terminal_repl",
                "turn_id": turn_id,
                "terminal_reason": str(
                    getattr(result, "terminal_reason", row.get("terminal_reason", "")) or ""
                ),
                "degraded": bool(getattr(result, "degraded", bool(row.get("degraded")))),
                "degradation_reason": str(
                    getattr(result, "degradation_reason", row.get("fallback_reason", "")) or ""
                ),
                "responding_provider": str(
                    getattr(result, "responding_provider", row.get("model_actual", "")) or ""
                ),
                "provider_failures": list(getattr(result, "provider_failures", []) or []),
            },
        )
        trace = AgentRunTrace(
            trace_id=trace_id,
            run_id=run_id,
            session_id=session_id,
            task_run=task_run,
            context_budget=budget,
            verification_plan=verification_plan,
            verification_result=verification_result,
            permission_decisions=permission_decisions,
            events=trace_events,
            metadata={
                "source": "terminal_repl",
                "turn_id": turn_id,
                "session_id": session_id,
                "event_count": len(trace_events),
            },
        )
        AgentRunTraceStore(state_dir).put(trace)
    return trace_id
