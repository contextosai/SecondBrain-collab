"""Decision-trace quality replay adapter."""

from __future__ import annotations

from typing import Any

from brain.obs import DecisionTraceStore, RuntimeObservationStore

from .models import QualityReplayCase
from .process_contracts import evaluate_process_contracts
from .replay_core import ReplayExecutionRequest, ReplayExecutionResult, not_runnable


class DecisionTraceReplayAdapter:
    name = "decision_trace"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        return _is_trace_replay_target(request.replay_case)

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        result = _execute_decision_trace_replay(
            request.replay_case,
            db_path=request.work_db_path,
        )
        return result or not_runnable(
            request.replay_case,
            adapter=self.name,
            reason="not a decision-trace replay target",
        )


def _execute_decision_trace_replay(
    replay_case: QualityReplayCase,
    *,
    db_path,
) -> ReplayExecutionResult | None:
    if not _is_trace_replay_target(replay_case):
        return None
    trace_id = _trace_id_for_replay(replay_case)
    if not trace_id:
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter="decision_trace",
            status="not_runnable",
            passed=False,
            runnable=False,
            reason="decision-trace replay requires trace_id",
            expected={"target_suite": replay_case.target_suite},
            actual={},
            metrics={"runnable": 0.0, "trace_found": 0.0},
        )
    trace_store = DecisionTraceStore(db_path)
    trace = trace_store.replay(trace_id)
    if trace is None:
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter="decision_trace",
            status="not_runnable",
            passed=False,
            runnable=False,
            reason=f"source decision trace not found: {trace_id}",
            expected={"trace_id": trace_id},
            actual={},
            metrics={"runnable": 0.0, "trace_found": 0.0},
        )
    observation_store = RuntimeObservationStore(db_path)
    events = observation_store.list_events(limit=200, trace_id=trace_id)
    tool_calls = observation_store.list_tool_calls(limit=200, trace_id=trace_id)
    process_contract = evaluate_process_contracts(
        trace=trace,
        events=events,
        tool_calls=tool_calls,
    )

    expected = {
        "trace_id": trace_id,
        "target_suite": replay_case.target_suite,
        "required_status": "completed",
        "failure_signatures": list(replay_case.failure_signatures),
        "process_contract": process_contract.get("contracts", []),
    }
    actual = _trace_actual(trace, process_contract=process_contract)
    metrics = _trace_metrics(trace, process_contract=process_contract)
    blockers = _trace_replay_blockers(
        trace=trace,
        failure_signatures=replay_case.failure_signatures,
        process_contract=process_contract,
    )
    passed = not blockers
    reason = "decision trace replay passed"
    if blockers:
        reason = "decision trace replay failed: " + "; ".join(blockers[:4])
    return ReplayExecutionResult(
        case_id=replay_case.case_id,
        adapter="decision_trace",
        status="passed" if passed else "failed",
        passed=passed,
        runnable=True,
        score=1.0 if passed else 0.0,
        reason=reason,
        expected=expected,
        actual=actual,
        metrics=metrics,
        metadata={
            "trace_id": trace_id,
            "route": replay_case.route,
            "lane": replay_case.lane,
            "source_status": trace.get("status"),
        },
    )


def _is_trace_replay_target(replay_case: QualityReplayCase) -> bool:
    suffix = (
        replay_case.target_suite.split(":", 1)[1]
        if ":" in replay_case.target_suite
        else replay_case.target_suite
    )
    route = str(replay_case.route or "").strip()
    lane = str(replay_case.lane or "").strip()
    return bool(
        replay_case.target_suite.startswith("internal_replay:")
        and (suffix in {"repl_prompt", "chat", "prompt"} or route or lane == "repl_prompt")
    )


def _trace_id_for_replay(replay_case: QualityReplayCase) -> str | None:
    source_metadata = replay_case.metadata.get("source_metadata")
    if not isinstance(source_metadata, dict):
        source_metadata = {}
    for payload in (replay_case.metadata, source_metadata):
        for key in ("trace_id", "source_trace_id"):
            value = str(payload.get(key) or "").strip()
            if value:
                return value
    return str(replay_case.trace_id or "").strip() or None


def _trace_actual(
    trace: dict[str, Any],
    *,
    process_contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    response = trace.get("response") if isinstance(trace.get("response"), dict) else {}
    manifests = trace.get("manifests") if isinstance(trace.get("manifests"), dict) else {}
    metadata = trace.get("metadata") if isinstance(trace.get("metadata"), dict) else {}
    return {
        "trace_id": trace.get("trace_id"),
        "request_id": trace.get("request_id"),
        "task_graph_id": trace.get("task_graph_id"),
        "session_id": trace.get("session_id"),
        "status": trace.get("status"),
        "goal": trace.get("goal"),
        "latency_ms": trace.get("latency_ms"),
        "route": metadata.get("route"),
        "decision_summary": metadata.get("decision_summary"),
        "plan": list(trace.get("plan") or []),
        "tool_calls": list(trace.get("tool_calls") or []),
        "step_results": list(response.get("step_results") or []),
        "error": response.get("error"),
        "manifest_counts": {
            "policy": len(manifests.get("policy_manifest") or []),
            "tools": len(manifests.get("tool_manifest") or []),
            "evidence": len(manifests.get("evidence_manifest") or []),
        },
        "process_contract": process_contract or {},
    }


def _trace_metrics(
    trace: dict[str, Any],
    *,
    process_contract: dict[str, Any] | None = None,
) -> dict[str, float]:
    response = trace.get("response") if isinstance(trace.get("response"), dict) else {}
    status = str(trace.get("status") or "unknown")
    process_score = process_contract.get("score") if isinstance(process_contract, dict) else None
    return {
        "runnable": 1.0,
        "trace_found": 1.0,
        "completed": 1.0 if status == "completed" else 0.0,
        "failed": 1.0 if status in {"failed", "blocked", "error"} else 0.0,
        "plan_step_count": float(len(trace.get("plan") or [])),
        "tool_call_count": float(len(trace.get("tool_calls") or [])),
        "step_result_count": float(len(response.get("step_results") or [])),
        "process_contract_score": float(process_score) if process_score is not None else 1.0,
    }


def _trace_replay_blockers(
    *,
    trace: dict[str, Any],
    failure_signatures: list[str],
    process_contract: dict[str, Any],
) -> list[str]:
    blockers: list[str] = []
    status = str(trace.get("status") or "unknown")
    if status != "completed":
        blockers.append(f"status:{status}")
    response = trace.get("response") if isinstance(trace.get("response"), dict) else {}
    if response.get("error"):
        blockers.append("error_present")
    for signature in failure_signatures:
        text = str(signature or "").strip()
        if text.startswith("status:") and text != "status:completed":
            blockers.append(f"failure_signature:{text}")
        elif text in {"failure_rate", "blocked_rate"}:
            blockers.append(f"failure_signature:{text}")
        elif text.startswith("process_contract_failed:"):
            blockers.append(f"failure_signature:{text}")
    if process_contract.get("status") == "failed":
        for contract_id in process_contract.get("failed_contract_ids") or ["unknown"]:
            blockers.append(f"process_contract_failed:{contract_id}")
    return sorted(dict.fromkeys(blockers))
