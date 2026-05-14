"""Tests for ``brain.harness`` — the ContextOS-style harness primitives."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from brain.decisions import RuntimeDecisionRecord
from brain.harness import (
    ApprovalGate,
    ApprovalMode,
    ApprovalOutcome,
    ContextPackManifest,
    EvalReport,
    IntentContract,
    KillSwitch,
    ProposalKind,
    Rollout,
    RolloutStage,
    SideEffectLevel,
    TypedProposal,
    build_decision_receipt,
    diff_manifests,
    evaluate_run,
    gate_pending_result,
    pre_side_effect_critic_hook,
)
from brain.harness.sdk_hooks import (
    _DEFAULT_REGISTRY,
    clear_plan_verified,
    mark_plan_verified,
    verify_marker_hook,
)


# ──────────────────────────── Phase 0 — IntentContract ────────────────────────


def test_intent_contract_accepts_valid_dotted_key():
    contract = IntentContract(
        intent="support.research.brief",
        title="brief",
        side_effect_level=SideEffectLevel.NETWORK,
        approval_tier="gate",
    )
    assert contract.requires_gate()
    assert not contract.requires_human_approval()


def test_intent_contract_rejects_invalid_key():
    with pytest.raises(ValueError):
        IntentContract(intent="bad-key", title="x")  # missing dotted format


def test_intent_contract_rejects_bad_approval_tier():
    with pytest.raises(ValueError):
        IntentContract(intent="support.research.brief", title="x", approval_tier="weird")


# ──────────────────────────── Phase 2 — Manifest ──────────────────────────────


def _manifest(version: str, items: list[dict]) -> ContextPackManifest:
    return ContextPackManifest.from_items("pack", version, items)


def test_manifest_hash_is_order_independent():
    base = _manifest(
        "1", [{"item_id": "a", "content_text": "x"}, {"item_id": "b", "content_text": "y"}]
    )
    rev = _manifest(
        "1", [{"item_id": "b", "content_text": "y"}, {"item_id": "a", "content_text": "x"}]
    )
    assert base.content_hash() == rev.content_hash()


def test_manifest_diff_detects_add_remove_change():
    base = _manifest(
        "1.0.0", [{"item_id": "a", "content_text": "x"}, {"item_id": "b", "content_text": "y"}]
    )
    nxt = _manifest(
        "1.1.0", [{"item_id": "b", "content_text": "y2"}, {"item_id": "c", "content_text": "z"}]
    )
    delta = diff_manifests(base, nxt)
    assert delta.added == ["c"]
    assert delta.removed == ["a"]
    assert delta.changed == ["b"]
    assert delta.is_breaking  # because something was removed
    assert "1.0.0→1.1.0" in delta.summary()


def test_manifest_diff_policy_and_tools():
    base = ContextPackManifest(
        pack_name="p", version="1", policy_rule_ids=["r1"], tool_allowlist=["t1"]
    )
    nxt = ContextPackManifest(
        pack_name="p", version="2", policy_rule_ids=["r2"], tool_allowlist=["t1", "t2"]
    )
    delta = diff_manifests(base, nxt)
    assert delta.policy_rules_added == ["r2"]
    assert delta.policy_rules_removed == ["r1"]
    assert delta.tools_added == ["t2"]
    assert delta.tools_removed == []


# ──────────────────────────── Phase 4 — Approval gates ────────────────────────


def test_approval_gate_grant_and_deny_roundtrip():
    gate = ApprovalGate(tool_id="some.tool", approval_mode=ApprovalMode.GATE)
    assert gate.outcome == ApprovalOutcome.PENDING
    granted = gate.grant("op1")
    assert granted.outcome == ApprovalOutcome.GRANTED
    assert granted.approver == "op1"
    assert granted.approval_token

    denied = gate.deny("op2", reason="too risky")
    assert denied.outcome == ApprovalOutcome.DENIED
    assert "too risky" in denied.rationale


def test_gate_pending_result_is_distinct_from_denied():
    gate = ApprovalGate(tool_id="vault.delete", approval_mode=ApprovalMode.HUMAN)
    result = gate_pending_result(tool_id="vault.delete", gate=gate, trace_id="t1")
    assert result.success is False
    assert result.data["gate_pending"] is True
    assert result.data["gate"]["tool_id"] == "vault.delete"
    # gate_pending intentionally does not set error_code — keeps it separate
    # from PERMISSION_DENIED/UNAVAILABLE/etc.
    assert result.error_code is None
    assert "gate_pending" in result.error_message


# ──────────────────────────── Phase 5 — Decision receipt ──────────────────────


class _FakeRunResult:
    def __init__(
        self,
        text="ok",
        session_id="sess",
        cost_usd=0.01,
        input_tokens=10,
        output_tokens=20,
        duration_s=1.5,
        stop_reason="end_turn",
    ):
        self.text = text
        self.session_id = session_id
        self.cost_usd = cost_usd
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.duration_s = duration_s
        self.stop_reason = stop_reason


def test_build_decision_receipt_emits_runtime_record():
    contract = IntentContract(
        intent="support.research.brief",
        title="brief",
        outputs={"summary": "exec summary"},
        side_effect_level=SideEffectLevel.NETWORK,
        approval_tier="gate",
    )
    manifest = ContextPackManifest(pack_name="p", version="1", item_hashes={"a": "h"})
    rec = build_decision_receipt(
        contract=contract,
        run_result=_FakeRunResult(),
        manifest=manifest,
        evidence_refs=["https://example.com/x", "[vault:y]"],
        rationale={"plan": "p"},
        approval_gate="gate",
    )
    assert isinstance(rec, RuntimeDecisionRecord)
    assert rec.decision_key == "support.research.brief"
    assert rec.actor_id == "support"  # first dotted segment of intent
    assert rec.budget_usage["cost_usd"] == pytest.approx(0.01)
    assert rec.budget_usage["input_tokens"] == 10
    assert "https://example.com/x" in rec.evidence_refs
    assert rec.metadata["pack_manifest"]["pack_name"] == "p"
    assert rec.approval_gate == "gate"


# ──────────────────────────── Phase 6 — Evaluators ────────────────────────────


def test_evaluate_run_pass_path():
    contract = IntentContract(
        intent="support.research.brief",
        title="brief",
        outputs={"summary": "summary"},
        sla={"max_duration_s": 60, "max_cost_usd": 1.0},
    )
    run = _FakeRunResult(text="A summary that mentions summary.", cost_usd=0.01, duration_s=1.0)
    report: EvalReport = evaluate_run(contract=contract, run_result=run)
    assert report.ok
    names = {v.evaluator for v in report.verdicts}
    assert names == {"policy", "utility", "latency", "safety", "economics"}


def test_evaluate_run_latency_fail():
    contract = IntentContract(
        intent="support.research.brief",
        title="brief",
        sla={"max_duration_s": 1, "max_cost_usd": 1.0},
    )
    run = _FakeRunResult(text="hi", duration_s=99)
    report = evaluate_run(contract=contract, run_result=run)
    assert not report.ok
    assert report.by_name()["latency"].status.value == "fail"


def test_evaluate_run_policy_denied_fails():
    contract = IntentContract(intent="support.research.brief", title="brief")
    run = _FakeRunResult(text="hi")
    report = evaluate_run(contract=contract, run_result=run, denied_tool_calls=2)
    assert not report.ok
    assert report.by_name()["policy"].status.value == "fail"


def test_evaluate_run_empty_text_fails_utility():
    contract = IntentContract(intent="support.research.brief", title="brief")
    run = _FakeRunResult(text="")
    report = evaluate_run(contract=contract, run_result=run)
    assert report.by_name()["utility"].status.value == "fail"


# ──────────────────────────── Phase 7 — Rollout ───────────────────────────────


def test_rollout_full_routes_everywhere():
    rollout = Rollout(intent="x", stage=RolloutStage.FULL)
    assert rollout.should_route_to_new("req-1")
    assert rollout.should_route_to_new("req-2")


def test_rollout_kill_switch_short_circuits(tmp_path: Path):
    ks = KillSwitch(path=tmp_path / "kill")
    ks.trip("incident-42")
    rollout = Rollout(intent="x", stage=RolloutStage.FULL, kill_switch=ks)
    assert not rollout.should_route_to_new("req-1")
    ks.reset()
    assert rollout.should_route_to_new("req-1")


def test_rollout_canary_buckets_are_deterministic():
    rollout = Rollout(intent="x", stage=RolloutStage.CANARY, percentage=10.0)
    # Same key must yield same routing decision across calls.
    first = rollout.should_route_to_new("stable-key-A")
    for _ in range(20):
        assert rollout.should_route_to_new("stable-key-A") == first


def test_rollout_shadow_never_serves_by_default():
    rollout = Rollout(intent="x", stage=RolloutStage.SHADOW)
    # shadow = 0% live traffic; baseline serves the user, new agent only runs
    # alongside for diff-only audits.
    assert rollout.should_route_to_new("anything") is False
    # Overriding the percentage opens the slice even in shadow stage.
    rollout2 = Rollout(intent="x", stage=RolloutStage.SHADOW, percentage=100.0)
    assert rollout2.should_route_to_new("anything") is True


# ──────────────────────────── Phase 8 — Proposals ─────────────────────────────


def test_typed_proposal_accept_reject():
    prop = TypedProposal(kind=ProposalKind.POLICY_RULE, target="allow:WebFetch", intent="x")
    assert prop.status == "open"
    accepted = prop.accept("op-a")
    assert accepted.status == "accepted"
    rejected = prop.reject("op-b", reason="violates SLA")
    assert rejected.status == "rejected"
    assert "violates SLA" in rejected.rationale


# ──────────────────────────── Phase 3 — Critic gate hook ─────────────────────


def _run(coro):
    return asyncio.run(coro)


def test_pre_side_effect_hook_blocks_unverified_session():
    clear_plan_verified("test-session")
    hook = pre_side_effect_critic_hook(side_effect_tools=("WebFetch",))
    out = _run(hook({"tool_name": "WebFetch", "session_id": "test-session"}, None, None))
    assert out.get("decision") == "block"
    assert "critic.verify" in out.get("reason", "").lower()


def test_pre_side_effect_hook_allows_after_mark():
    clear_plan_verified("test-session-2")
    mark_plan_verified("test-session-2")
    hook = pre_side_effect_critic_hook(side_effect_tools=("WebFetch",))
    out = _run(hook({"tool_name": "WebFetch", "session_id": "test-session-2"}, None, None))
    assert out == {}


def test_pre_side_effect_hook_lets_read_only_pass():
    hook = pre_side_effect_critic_hook(side_effect_tools=("WebFetch",))
    out = _run(hook({"tool_name": "Read", "session_id": "s"}, None, None))
    assert out == {}


def test_verify_marker_hook_marks_session():
    clear_plan_verified("mk-1")
    marker = verify_marker_hook()
    _run(marker({"session_id": "mk-1"}, None, None))
    assert _DEFAULT_REGISTRY.is_verified("mk-1")
    clear_plan_verified("mk-1")
