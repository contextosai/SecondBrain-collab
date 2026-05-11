"""Best-effort AgentRunTrace receipts for direct AgentHarness turns."""

from __future__ import annotations

import re
from contextlib import suppress
from pathlib import Path
from typing import Any

from brain.agent_harness.contracts import (
    AgentRunEngine,
    AgentRunnerKind,
    AgentRunStatus,
    AgentRunTrace,
    AgentRunTraceEvent,
    ContextBudget,
    PermissionDecision,
    PermissionDecisionStatus,
    TaskRun,
)
from brain.agent_harness.trace_store import AgentRunTraceStore


def _clean_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "_", str(value or "").strip())
    return cleaned.strip("._:-") or "agent_turn"


def agent_turn_trace_id(turn_id: str) -> str:
    """Return the stable AgentRunTrace id for one direct harness turn."""

    return f"trace_agent_{_clean_id(turn_id)}"


def _run_id(turn_id: str) -> str:
    return f"run_agent_{_clean_id(turn_id)}"


def _coerce_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _coerce_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _runner_kind(value: str) -> AgentRunnerKind:
    with suppress(ValueError):
        return AgentRunnerKind(str(value or "").strip().lower())
    return AgentRunnerKind.AGENTIC


def _terminal_status(status: str) -> AgentRunStatus:
    normalized = str(status or "").strip().lower()
    if normalized == "failed":
        return AgentRunStatus.FAILED
    if normalized == "cancelled":
        return AgentRunStatus.CANCELLED
    return AgentRunStatus.COMPLETED


def _tool_event_type(status: str) -> str:
    normalized = str(status or "").strip().lower()
    if normalized in {"failed", "error", "timed_out", "timed_out_late"}:
        return "agent.tool_failed"
    if normalized in {"denied", "blocked"}:
        return "agent.tool_denied"
    return "agent.tool_completed"


def _context_budget(
    *,
    run_id: str,
    result: Any | None,
    tool_results: list[dict[str, Any]],
    budget_snapshot: dict[str, Any],
    context_window: int,
    surface: str,
) -> ContextBudget:
    input_tokens = _coerce_int(getattr(result, "input_tokens", 0))
    output_tokens = _coerce_int(getattr(result, "output_tokens", 0))
    model_context_window = _coerce_int(context_window)
    total_tokens = input_tokens + output_tokens
    denominator = model_context_window or max(total_tokens, 1)
    return ContextBudget(
        run_id=run_id,
        model_context_window=model_context_window,
        max_input_tokens=model_context_window,
        used_input_tokens=input_tokens,
        max_output_tokens=output_tokens,
        reserved_output_tokens=output_tokens,
        max_tool_calls=_coerce_int(budget_snapshot.get("tool_calls_max")),
        used_tool_calls=len(tool_results),
        max_wall_time_sec=_coerce_int(budget_snapshot.get("timeout_s")),
        percent_used=round((total_tokens / denominator) * 100, 2),
        metadata={
            "source": surface,
            "total_tokens": total_tokens,
            "cache_read_tokens": _coerce_int(getattr(result, "cache_read_tokens", 0)),
            "cache_creation_tokens": _coerce_int(getattr(result, "cache_creation_tokens", 0)),
            "cost_usd": _coerce_float(getattr(result, "cost_usd", 0.0)),
            "budget_snapshot": dict(budget_snapshot),
            "terminal_reason": str(getattr(result, "terminal_reason", "") or ""),
        },
    )


def _permission_decisions(
    *,
    run_id: str,
    task_id: str,
    permission_denials: list[str],
    surface: str,
) -> list[PermissionDecision]:
    return [
        PermissionDecision(
            decision_id=f"perm_{_clean_id(task_id)}_{idx}",
            run_id=run_id,
            task_id=task_id,
            action=str(tool_name),
            action_class="tool_execution",
            decision=PermissionDecisionStatus.DENY,
            approval_required=False,
            actor=surface,
            reason="Tool call denied by plan mode or a pre-tool hook.",
            metadata={"source": surface, "terminal_reason": "permission_denial"},
        )
        for idx, tool_name in enumerate(permission_denials, start=1)
    ]


def record_agent_harness_turn_trace(
    *,
    state_dir: Path | str,
    session_id: str,
    turn_id: str,
    message: str,
    provider: str,
    model_name: str,
    result: Any | None,
    tool_results: list[dict[str, Any]] | None = None,
    permission_denials: list[str] | None = None,
    budget_snapshot: dict[str, Any] | None = None,
    context_pack: dict[str, Any] | None = None,
    context_window: int = 0,
    surface: str = "agent_harness",
    runner_kind: str = "agentic",
    status: str = "completed",
    error: str = "",
    metadata: dict[str, Any] | None = None,
) -> str:
    """Persist an AgentRunTrace for one direct ``AgentHarness.run_turn`` call."""

    trace_id = agent_turn_trace_id(turn_id)
    with suppress(Exception):
        run_id = _run_id(turn_id)
        tool_rows = [dict(item) for item in tool_results or [] if isinstance(item, dict)]
        budget = _context_budget(
            run_id=run_id,
            result=result,
            tool_results=tool_rows,
            budget_snapshot=dict(budget_snapshot or {}),
            context_window=context_window,
            surface=surface,
        )
        denials = [str(item) for item in permission_denials or [] if str(item).strip()]
        permission_rows = _permission_decisions(
            run_id=run_id,
            task_id=turn_id,
            permission_denials=denials,
            surface=surface,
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
        terminal_status = _terminal_status(status)
        events = [
            AgentRunTraceEvent(
                event_type="agent.turn_started",
                run_id=run_id,
                session_id=session_id,
                status="running",
                summary=message[:500],
                payload={
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "provider": provider,
                    "model": model_name,
                    "surface": surface,
                },
            )
        ]
        for idx, item in enumerate(tool_rows, start=1):
            events.append(
                AgentRunTraceEvent(
                    event_id=f"evt_agent_{_clean_id(turn_id)}_tool_{idx}",
                    event_type=_tool_event_type(str(item.get("status") or "")),
                    run_id=run_id,
                    session_id=session_id,
                    status=str(item.get("status") or ""),
                    summary=str(item.get("tool_name") or item.get("name") or "tool"),
                    payload={**item, "turn_id": turn_id},
                )
            )
        events.append(
            AgentRunTraceEvent(
                event_type="agent.failed"
                if terminal_status == AgentRunStatus.FAILED
                else "agent.completed",
                run_id=run_id,
                session_id=session_id,
                status=terminal_status.value,
                summary=str(error or getattr(result, "text", "") or "")[:500],
                payload={
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "text": str(getattr(result, "text", "") or ""),
                    "error": error,
                    "terminal_reason": str(getattr(result, "terminal_reason", "") or ""),
                },
            )
        )
        trace_metadata = {
            "source": surface,
            "turn_id": turn_id,
            "session_id": session_id,
            "event_count": len(events),
            "context_pack_keys": sorted((context_pack or {}).keys()),
        }
        trace_metadata.update(dict(metadata or {}))
        task_run = TaskRun(
            run_id=run_id,
            task_id=turn_id,
            session_id=session_id,
            trace_id=trace_id,
            engine=AgentRunEngine.NATIVE,
            runner_kind=_runner_kind(runner_kind),
            status=terminal_status,
            title=message[:80],
            goal=message,
            provider=provider,
            model=model_name,
            context_budget=budget,
            permission_decisions=permission_rows,
            evidence_refs=list(dict.fromkeys([*citations, *web_refs])),
            error=error,
            metadata=trace_metadata,
        )
        trace = AgentRunTrace(
            trace_id=trace_id,
            run_id=run_id,
            session_id=session_id,
            task_run=task_run,
            context_budget=budget,
            permission_decisions=permission_rows,
            events=events,
            metadata=trace_metadata,
        )
        AgentRunTraceStore(state_dir).put(trace)
    return trace_id
