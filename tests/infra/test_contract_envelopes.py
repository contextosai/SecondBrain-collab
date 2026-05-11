"""Contract envelope validation tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from brain.contracts import (
    BudgetReport,
    CompiledPrompt,
    CompilerManifests,
    CompilerOutputEnvelope,
    ContextBlock,
    ContextLedger,
    ObservabilityRequestEnvelope,
    ObservabilitySuccessEnvelope,
    OrchestratorPausedEnvelope,
    RuntimeControls,
    ToolManagerConstraints,
    ToolManagerRequestEnvelope,
)


def test_compiler_output_envelope_accepts_valid_payload() -> None:
    envelope = CompilerOutputEnvelope(
        compiled_prompt=CompiledPrompt(
            system="You are a governed assistant.",
            developer="Follow manifests.",
            task="Handle request",
            context_blocks=[
                ContextBlock(
                    block_id="policy_1",
                    bucket="policy",
                    content="Policy rule active",
                    priority=100,
                )
            ],
        ),
        manifests=CompilerManifests(),
        runtime_controls=RuntimeControls(),
        budget_report=BudgetReport(total=4000, used=1200, by_bucket_used={"policy": 300}),
        context_ledger=ContextLedger(
            pack_id="cp_test",
            intent="support.returns",
            request_id="req_1",
            policy_rule_ids=["R_TEST"],
            tool_capabilities=["vault_search"],
            context_snapshot_hash="sha256:abc",
        ),
    )
    assert envelope.budget_report.total == 4000
    assert envelope.compiled_prompt.context_blocks[0].bucket == "policy"
    assert envelope.context_ledger.tool_capabilities == ["vault_search"]


def test_tool_manager_constraints_rejects_invalid_timeout() -> None:
    with pytest.raises(ValidationError):
        ToolManagerConstraints(allow=True, timeout_ms=0)


def test_tool_manager_request_requires_constraints() -> None:
    with pytest.raises(ValidationError):
        ToolManagerRequestEnvelope(  # type: ignore[call-arg]
            tool_id="adp_oms.get_order",
            args={"order_id": "123"},
        )


def test_orchestrator_paused_requires_handoff_sla() -> None:
    paused = OrchestratorPausedEnvelope(
        status="paused",
        reason="approval_required",
        approval_gate="GATE_HIGH_VALUE",
        handoff={"queue": "human_review", "sla_minutes": 30},
    )
    assert paused.handoff.sla_minutes == 30

    with pytest.raises(ValidationError):
        OrchestratorPausedEnvelope(
            status="paused",
            reason="approval_required",
            approval_gate="GATE_HIGH_VALUE",
            handoff={"queue": "human_review", "sla_minutes": 0},
        )


def test_observability_request_requires_request_id_and_events() -> None:
    envelope = ObservabilityRequestEnvelope(
        request_id="req_1",
        events=["policy_evaluated", "tool_called"],
        manifests={"policy_manifest": []},
    )
    assert envelope.request_id == "req_1"
    assert len(envelope.events) == 2

    with pytest.raises(ValidationError):
        ObservabilityRequestEnvelope(  # type: ignore[call-arg]
            events=["tool_called"],
        )


def test_observability_success_allows_latency_metric() -> None:
    payload = ObservabilitySuccessEnvelope(
        trace_id="trace_123",
        artifact_ids=["decision_log_1", "tool_manifest_1"],
        metrics={"latency_ms": 42.5},
    )
    assert payload.metrics is not None
    assert payload.metrics.latency_ms == 42.5
