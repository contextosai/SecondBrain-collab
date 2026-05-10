"""Policy bundle evaluator integration tests."""

from __future__ import annotations

from brain.policies import (
    BundleRule,
    BundleThen,
    PolicyBundle,
    PolicyBundleEvaluator,
    PolicyEngine,
    ProofObligation,
)


def test_bundle_evaluator_denies_by_rule_and_collects_metadata() -> None:
    bundle = PolicyBundle(
        bundle_id="returns_v1",
        priority=10,
        rules=(
            BundleRule(
                rule_id="R_ORDER_TOO_OLD",
                applies_to={"intent": "support.returns"},
                when={"path": "request.order_age_days", "op": "gt", "value": 30},
                then=BundleThen(allow=False, prohibits=("process_refund",)),
            ),
        ),
        proof_obligations=(
            ProofObligation(
                po_id="PO_REFUND_PROOF",
                when={"action": "issue_refund"},
                must_attach=("tool_transcript_ref",),
            ),
        ),
    )
    evaluator = PolicyBundleEvaluator([bundle])

    result = evaluator.evaluate(
        intent="support.returns",
        task="issue_refund",
        context={"request": {"order_age_days": 45}, "action": "issue_refund"},
    )

    assert result.allowed is False
    assert "R_ORDER_TOO_OLD" in result.reason
    assert "process_refund" in result.prohibitions
    assert "PO_REFUND_PROOF" in result.proof_obligations


def test_policy_engine_surfaces_approval_gates_from_bundles() -> None:
    bundle = PolicyBundle(
        bundle_id="finance_v1",
        rules=(
            BundleRule(
                rule_id="R_HIGH_VALUE_GATE",
                applies_to={"intent": "finance.credit.adjust"},
                when={"path": "request.amount", "op": "gte", "value": 100},
                then=BundleThen(allow=True, requires_approval_gate="GATE_FINANCE_APPROVAL"),
            ),
        ),
    )
    engine = PolicyEngine(
        allowlist={"issue_refund"},
        bundle_evaluator=PolicyBundleEvaluator([bundle]),
    )

    decision = engine.evaluate(
        "issue_refund",
        '{"amount":250}',
        is_read_only=False,
        confirm_write=True,
        intent="finance.credit.adjust",
        task="issue_refund",
        runtime_context={"request": {"amount": 250}},
    )

    assert decision.allowed is True
    assert "GATE_FINANCE_APPROVAL" in decision.approval_gates
    assert "R_HIGH_VALUE_GATE" in decision.active_policy_rules
