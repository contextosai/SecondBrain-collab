"""Approval gate behavior through ActionGateway."""

from __future__ import annotations

from dataclasses import dataclass

from brain.orchestrator import ActionGateway, ApprovalStore
from brain.policies import BundleRule, BundleThen, PolicyBundle, PolicyBundleEvaluator, PolicyEngine
from brain.state import EventLog


@dataclass
class StubRegistry:
    calls: int = 0

    def execute(self, capability: str, args: dict) -> dict:
        self.calls += 1
        return {"ok": True, "capability": capability, "args": args}

    def is_read_only(self, capability: str) -> bool:
        _ = capability
        return False


def test_action_gateway_pauses_until_gate_is_approved(test_env):
    bundle = PolicyBundle(
        bundle_id="finance_v1",
        rules=(
            BundleRule(
                rule_id="R_FINANCE_GATE",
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

    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    approval_store = ApprovalStore(db_path)
    registry = StubRegistry()

    gateway = ActionGateway(
        registry=registry,
        event_log=event_log,
        allowlist={"issue_refund"},
        policy_engine=engine,
        approval_store=approval_store,
    )

    paused = gateway.invoke(
        "issue_refund",
        {"intent": "finance.credit.adjust", "request": {"amount": 250}},
        session_id="sess_approval_1",
        confirm_write=True,
    )

    assert paused.get("status") == "paused"
    assert paused.get("reason") == "approval_required"
    assert paused.get("approval_gate") == "GATE_FINANCE_APPROVAL"
    assert registry.calls == 0

    approval_store.record_decision(
        subject_id="sess_approval_1",
        gate_id="GATE_FINANCE_APPROVAL",
        decision="approved",
        approver="fin_mgr_1",
    )

    allowed = gateway.invoke(
        "issue_refund",
        {"intent": "finance.credit.adjust", "request": {"amount": 250}},
        session_id="sess_approval_1",
        confirm_write=True,
    )

    assert allowed.get("ok") is True
    assert registry.calls == 1
