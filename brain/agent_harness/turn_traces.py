"""Best-effort AgentRunTrace receipts for direct AgentHarness turns."""

from __future__ import annotations

import re
from hashlib import sha256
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
    TaskContract,
    TaskRun,
)
from brain.agent_harness.trace_verification import build_trace_verification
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
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return 0


def _coerce_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return 0.0


def _runner_kind(value: str) -> AgentRunnerKind:
    with suppress(ValueError):
        return AgentRunnerKind(str(value or "").strip().lower())
    return AgentRunnerKind.AGENTIC


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, dict):
        return [str(key) for key in value if str(key).strip()]
    if isinstance(value, (list, tuple, set, frozenset)):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)] if str(value).strip() else []


def _context_ref_candidates(context_pack: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in ("evidence", "relevant_facts", "durable_facts", "prior_decisions"):
        rows = context_pack.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict):
                for ref_key in (
                    "evidence_id",
                    "source_id",
                    "source_anchor",
                    "path",
                    "anchor",
                    "id",
                ):
                    value = row.get(ref_key)
                    if value:
                        refs.append(str(value))
                        break
            elif row:
                refs.append(str(row))
    return list(dict.fromkeys(refs))


def _context_evidence_count(context_pack: dict[str, Any]) -> int:
    return sum(
        len(context_pack.get(key) or [])
        for key in ("evidence", "relevant_facts", "durable_facts", "prior_decisions")
        if isinstance(context_pack.get(key), list)
    )


def _text_digest(value: Any) -> str:
    text = str(value or "")
    return sha256(text.encode("utf-8")).hexdigest() if text else ""


def _response_receipt(result: Any | None) -> dict[str, Any]:
    text = str(getattr(result, "text", "") or "")
    return {
        "response_length": len(text),
        "response_sha256": _text_digest(text),
        "local_citation_count": len(getattr(result, "local_citations", []) or []),
        "web_citation_count": len(getattr(result, "web_citations", []) or []),
        "terminal_reason": str(getattr(result, "terminal_reason", "") or ""),
        "raw_response_included": False,
    }


def _contract_allowed_tools(
    *,
    context_pack: dict[str, Any],
    allowed_tools: list[str],
    tool_results: list[dict[str, Any]],
    permission_denials: list[str],
) -> list[str]:
    names: list[str] = []
    for key in ("allowed_tools", "allowed_actions", "tool_capabilities"):
        names.extend(_string_list(context_pack.get(key)))
    names.extend(allowed_tools)
    names.extend(str(row.get("tool_name") or "") for row in tool_results if isinstance(row, dict))
    names.extend(permission_denials)
    return sorted({name for name in names if name})


def _risk_class(
    *,
    tool_results: list[dict[str, Any]],
    permission_denials: list[str],
    allowed_tools: list[str],
) -> str:
    if permission_denials:
        return "restricted"
    lowered = {name.lower() for name in allowed_tools}
    if any(
        term in name for name in lowered for term in ("delete", "destructive", "send", "publish")
    ):
        return "high"
    if any(row.get("status") == "error" for row in tool_results if isinstance(row, dict)):
        return "medium"
    return "medium" if tool_results else "low"


def _build_task_contract(
    *,
    task_id: str,
    message: str,
    context_pack: dict[str, Any],
    allowed_tools: list[str],
    tool_results: list[dict[str, Any]],
    permission_denials: list[str],
    budget_snapshot: dict[str, Any],
    result: Any | None,
    surface: str,
) -> TaskContract:
    resolved_allowed_tools = _contract_allowed_tools(
        context_pack=context_pack,
        allowed_tools=allowed_tools,
        tool_results=tool_results,
        permission_denials=permission_denials,
    )
    objective = message.strip() or "(empty user message)"
    terminal_reason = str(getattr(result, "terminal_reason", "") or "")
    task_type = "tool_assisted" if tool_results else "direct_answer"
    if terminal_reason and terminal_reason not in {"end_turn", "stop"}:
        task_type = f"{task_type}:{terminal_reason}"
    max_steps = _coerce_int(budget_snapshot.get("steps_max") or budget_snapshot.get("max_steps"))
    max_tool_calls = _coerce_int(
        budget_snapshot.get("tool_calls_max") or budget_snapshot.get("max_tool_calls")
    )
    success_criteria = ["final_response_non_empty", "respect_runtime_budget"]
    if _context_evidence_count(context_pack):
        success_criteria.append("ground_response_in_compiled_context")
    if resolved_allowed_tools:
        success_criteria.append("use_only_allowed_tools")
    return TaskContract(
        task_id=task_id,
        task_type=task_type,
        objective=objective,
        constraints=_string_list(context_pack.get("constraints")),
        risk_class=_risk_class(
            tool_results=tool_results,
            permission_denials=permission_denials,
            allowed_tools=resolved_allowed_tools,
        ),
        allowed_tools=resolved_allowed_tools,
        approval_required=bool(permission_denials),
        success_criteria=success_criteria,
        stop_conditions=[
            item
            for item in (
                f"max_steps={max_steps}" if max_steps else "",
                f"max_tool_calls={max_tool_calls}" if max_tool_calls else "",
                f"timeout_s={budget_snapshot.get('timeout_s')}"
                if budget_snapshot.get("timeout_s") is not None
                else "",
            )
            if item
        ],
        source_context_refs=_context_ref_candidates(context_pack),
        metadata={
            "source": surface,
            "context_pack_keys": sorted(context_pack.keys()),
            "evidence_count": _context_evidence_count(context_pack),
            "terminal_reason": terminal_reason,
        },
    )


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
    allowed_tools: list[str] | None = None,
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
        context_payload = dict(context_pack or {})
        denials = [str(item) for item in permission_denials or [] if str(item).strip()]
        allowed_tool_names = [str(item) for item in allowed_tools or [] if str(item).strip()]
        task_contract = _build_task_contract(
            task_id=turn_id,
            message=message,
            context_pack=context_payload,
            allowed_tools=allowed_tool_names,
            tool_results=tool_rows,
            permission_denials=denials,
            budget_snapshot=dict(budget_snapshot or {}),
            result=result,
            surface=surface,
        )
        budget = _context_budget(
            run_id=run_id,
            result=result,
            tool_results=tool_rows,
            budget_snapshot=dict(budget_snapshot or {}),
            context_window=context_window,
            surface=surface,
        )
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
                summary=task_contract.objective[:500],
                payload={
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "provider": provider,
                    "model": model_name,
                    "surface": surface,
                },
            )
        ]
        events.append(
            AgentRunTraceEvent(
                event_type="agent.task_contract",
                run_id=run_id,
                session_id=session_id,
                status="compiled",
                summary=task_contract.objective[:500],
                payload=task_contract.model_dump(mode="json"),
            )
        )
        events.append(
            AgentRunTraceEvent(
                event_type="agent.context_compiled",
                run_id=run_id,
                session_id=session_id,
                status="compiled",
                summary=f"{_context_evidence_count(context_payload)} evidence item(s)",
                payload={
                    "context_pack_keys": sorted(context_payload.keys()),
                    "context_refs": task_contract.source_context_refs,
                    "evidence_count": _context_evidence_count(context_payload),
                    "raw_context_included": False,
                },
            )
        )
        events.append(
            AgentRunTraceEvent(
                event_type="agent.budget_assigned",
                run_id=run_id,
                session_id=session_id,
                status="assigned",
                summary=f"{budget.max_wall_time_sec}s / {budget.max_tool_calls} tool call(s)",
                payload=budget.model_dump(mode="json"),
            )
        )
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
                event_type="agent.output_composed",
                run_id=run_id,
                session_id=session_id,
                status=str(getattr(result, "terminal_reason", "") or "end_turn"),
                summary="final response composed",
                payload=_response_receipt(result),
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
                summary=str(error or "final response completed")[:500],
                payload={
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "error": error,
                    **_response_receipt(result),
                    "terminal_reason": str(getattr(result, "terminal_reason", "") or ""),
                },
            )
        )
        verification_plan, verification_result = build_trace_verification(
            run_id=run_id,
            task_id=turn_id,
            goal=task_contract.objective,
            events=events,
            response_present=bool(str(getattr(result, "text", "") or "").strip()),
            context_refs=task_contract.source_context_refs,
            source=surface,
        )
        trace_metadata = {
            "source": surface,
            "turn_id": turn_id,
            "session_id": session_id,
            "event_count": len(events),
            "context_pack_keys": sorted(context_payload.keys()),
            "replay_coverage": {
                "task_contract": True,
                "context_budget": True,
                "context_compiled_event": True,
                "output_composed_event": True,
                "raw_context_excluded": True,
                "raw_response_excluded_from_output_composed": True,
                "raw_response_excluded_from_completed": True,
                "verification_receipt": True,
            },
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
            title=task_contract.objective[:80],
            goal=task_contract.objective,
            provider=provider,
            model=model_name,
            task_contract=task_contract,
            context_budget=budget,
            verification_plan=verification_plan,
            verification_result=verification_result,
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
            task_contract=task_contract,
            context_budget=budget,
            verification_plan=verification_plan,
            verification_result=verification_result,
            permission_decisions=permission_rows,
            events=events,
            metadata=trace_metadata,
        )
        AgentRunTraceStore(state_dir).put(trace)
    return trace_id
