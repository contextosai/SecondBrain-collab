"""Verification receipts for replayable agent traces."""

from __future__ import annotations

from typing import Any

from brain.agent_harness.contracts import (
    AgentRunTraceEvent,
    VerificationCheckResult,
    VerificationCheckSpec,
    VerificationPlan,
    VerificationResultBridge,
    VerificationStatus,
)

_GENERATED_TEXT_EVENT_TYPES = {
    "agent.completed",
    "agent.failed",
    "agent.output_composed",
    "chat.assistant_text",
    "chat.completed",
    "chat.failed",
    "chat.reflection",
    "chat.response",
    "chat.thinking",
    "chat.token",
}


def _payload(event: AgentRunTraceEvent) -> dict[str, Any]:
    return event.payload if isinstance(event.payload, dict) else {}


def _has_terminal_event(events: list[AgentRunTraceEvent]) -> bool:
    return any(
        event.event_type in {"agent.completed", "agent.failed", "chat.completed", "chat.failed"}
        for event in events
    )


def _has_unsafe_generated_text(events: list[AgentRunTraceEvent]) -> bool:
    for event in events:
        if event.event_type not in _GENERATED_TEXT_EVENT_TYPES:
            continue
        payload = _payload(event)
        if "text" in payload:
            return True
        if payload.get("raw_text_included") is True:
            return True
        if payload.get("raw_response_included") is True:
            return True
    return False


def _context_refs_preserved(
    events: list[AgentRunTraceEvent],
    context_refs: list[str],
) -> bool:
    if not context_refs:
        return True
    expected = {str(ref) for ref in context_refs if str(ref).strip()}
    observed: set[str] = set()
    for event in events:
        payload = _payload(event)
        for key in ("context_refs", "source_context_refs", "evidence_refs"):
            refs = payload.get(key)
            if isinstance(refs, list):
                observed.update(str(ref) for ref in refs if str(ref).strip())
    return expected.issubset(observed)


def _result_status(results: list[VerificationCheckResult]) -> VerificationStatus:
    required_failed = any(
        item.status == "fail" and item.metadata.get("required", True) is not False
        for item in results
    )
    if required_failed:
        return VerificationStatus.FAIL
    if any(item.status == "skipped" for item in results):
        return VerificationStatus.CONDITIONAL_PASS
    return VerificationStatus.PASS


def build_trace_verification(
    *,
    run_id: str,
    task_id: str,
    goal: str,
    events: list[AgentRunTraceEvent],
    response_present: bool,
    context_refs: list[str] | None = None,
    source: str = "",
) -> tuple[VerificationPlan, VerificationResultBridge]:
    """Build a deterministic verification receipt for an exported trace."""

    refs = [str(ref) for ref in context_refs or [] if str(ref).strip()]
    checks = [
        VerificationCheckSpec(
            name="final_response_non_empty",
            description="The turn produced a non-empty final response before completion.",
            expected="response_present=true",
            required=True,
        ),
        VerificationCheckSpec(
            name="terminal_event_recorded",
            description="The trace contains an explicit terminal event.",
            expected="agent/chat completed or failed event",
            required=True,
        ),
        VerificationCheckSpec(
            name="generated_text_redacted",
            description="Generated text is represented by receipts, not raw trace payload text.",
            expected="no generated trace event payload contains raw text",
            required=True,
        ),
        VerificationCheckSpec(
            name="context_refs_preserved",
            description="Compiled context evidence refs are retained in replay receipts.",
            expected="source context refs are present when context evidence exists",
            required=bool(refs),
            evidence_refs=refs,
        ),
    ]
    plan = VerificationPlan(
        run_id=run_id,
        task_id=task_id,
        goal=goal,
        owner_role="trace_verifier",
        decision_right="approve",
        checks=checks,
        required_evidence=refs,
        success_criteria=[check.name for check in checks if check.required],
        metadata={"source": source, "verification_kind": "deterministic_trace_receipt"},
    )
    check_results = [
        VerificationCheckResult(
            name="final_response_non_empty",
            status="pass" if response_present else "fail",
            details="Final response receipt has non-zero text length."
            if response_present
            else "Final response receipt is empty.",
            metadata={"required": True},
        ),
        VerificationCheckResult(
            name="terminal_event_recorded",
            status="pass" if _has_terminal_event(events) else "fail",
            details="Trace contains a terminal completion or failure event."
            if _has_terminal_event(events)
            else "Trace is missing a terminal completion or failure event.",
            metadata={"required": True},
        ),
        VerificationCheckResult(
            name="generated_text_redacted",
            status="fail" if _has_unsafe_generated_text(events) else "pass",
            details="Generated trace payloads contain only hash/length receipts."
            if not _has_unsafe_generated_text(events)
            else "Generated trace payloads still contain raw text.",
            metadata={"required": True},
        ),
        VerificationCheckResult(
            name="context_refs_preserved",
            status="pass"
            if _context_refs_preserved(events, refs)
            else "fail"
            if refs
            else "skipped",
            details="Context refs are present in replay receipts."
            if refs and _context_refs_preserved(events, refs)
            else "Trace has no context refs to verify."
            if not refs
            else "Expected context refs were not retained in replay receipts.",
            evidence_refs=refs,
            metadata={"required": bool(refs)},
        ),
    ]
    return plan, VerificationResultBridge(
        run_id=run_id,
        plan_id=plan.plan_id,
        task_id=task_id,
        owner_role="trace_verifier",
        decision_right="approve",
        status=_result_status(check_results),
        checks=check_results,
        final_confidence=1.0 if _result_status(check_results) == VerificationStatus.PASS else 0.0,
        source_model="deterministic_trace_receipt",
        metadata={"source": source, "verification_kind": "deterministic_trace_receipt"},
    )
