"""Tests for brain.kernel.run_context — RunContext, RunBudget, SafetyMode."""

from __future__ import annotations

import time

from brain.agent_identity import (
    LocalIdentityIssuer,
    Scope,
    principal_chain_for_context,
    user_principal,
)
from brain.kernel.run_context import (
    LocaleCode,
    RunBudget,
    RunContext,
    SafetyMode,
)

# ---------------------------------------------------------------------------
# RunBudget
# ---------------------------------------------------------------------------


def test_run_budget_defaults():
    b = RunBudget()
    assert b.max_tool_calls == 20
    assert b.tool_calls_used == 0
    assert not b.budget_exceeded()


def test_run_budget_tool_calls_exceeded():
    b = RunBudget(max_tool_calls=3)
    b.tool_calls_used = 3
    assert b.budget_exceeded()


def test_run_budget_remaining():
    b = RunBudget(max_tool_calls=5)
    b.tool_calls_used = 2
    assert b.remaining_tool_calls() == 3


def test_run_budget_to_dict():
    b = RunBudget(max_tool_calls=10, max_prompt_tokens=1000)
    d = b.to_dict()
    assert d["max_tool_calls"] == 10
    assert d["max_prompt_tokens"] == 1000
    assert "tool_calls_used" in d


def test_run_budget_latency_exceeded():
    b = RunBudget(max_latency_ms=100)
    b.latency_ms_used = 101.0
    assert b.budget_exceeded()


# ---------------------------------------------------------------------------
# RunContext construction
# ---------------------------------------------------------------------------


def test_run_context_create_defaults():
    ctx = RunContext.create()
    assert ctx.run_id.startswith("run_")
    assert len(ctx.trace_id) == 32
    assert ctx.agent_name == "default"
    assert ctx.safety_mode == SafetyMode.NORMAL
    assert ctx.locale == LocaleCode.EN_US
    assert ctx.metadata == {}
    assert ctx.actor == "agent"
    assert ctx.user_sid == ""
    assert ctx.principal_chain == [
        {
            "kind": "service",
            "id": "secondbrain.agent",
            "tenant_id": "",
            "display": "agent",
        }
    ]


def test_run_context_create_kwargs():
    ctx = RunContext.create(
        agent_name="travel",
        intent="plan Paris trip",
        user_sid="user_xyz",
        session_id="sess_abc",
        safety_mode=SafetyMode.SAFE,
        locale=LocaleCode.EN_IN,
        metadata={"source": "cli"},
    )
    assert ctx.agent_name == "travel"
    assert ctx.intent == "plan Paris trip"
    assert ctx.user_sid == "user_xyz"
    assert ctx.session_id == "sess_abc"
    assert ctx.safety_mode == SafetyMode.SAFE
    assert ctx.locale == LocaleCode.EN_IN
    assert ctx.metadata["source"] == "cli"
    assert ctx.identity.to_dict()["root_user_id"] == "user_xyz"


def test_run_context_create_normalizes_principal_chain():
    principal = user_principal("user_xyz", tenant_id="tenant-a")
    ctx = RunContext.create(
        agent_name="travel",
        user_sid="ignored_when_chain_explicit",
        principal_chain=[principal],
    )

    assert ctx.principal_chain == [
        {
            "kind": "user",
            "id": "user_xyz",
            "tenant_id": "tenant-a",
            "display": "",
        }
    ]
    assert ctx.principal_chain_values()[0].id == "user_xyz"
    assert principal_chain_for_context(ctx)[0].id == "user_xyz"


def test_run_context_unique_ids():
    ctx1 = RunContext.create()
    ctx2 = RunContext.create()
    assert ctx1.run_id != ctx2.run_id
    assert ctx1.trace_id != ctx2.trace_id


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_elapsed_ms_increases():
    ctx = RunContext.create()
    t1 = ctx.elapsed_ms()
    time.sleep(0.01)
    t2 = ctx.elapsed_ms()
    assert t2 > t1


def test_next_span_id_increments():
    ctx = RunContext.create()
    s1 = ctx.next_span_id()
    s2 = ctx.next_span_id()
    assert s1 != s2
    assert "_s0001" in s1
    assert "_s0002" in s2


def test_is_safe_mode():
    ctx_normal = RunContext.create(safety_mode=SafetyMode.NORMAL)
    assert not ctx_normal.is_safe_mode()

    ctx_safe = RunContext.create(safety_mode=SafetyMode.SAFE)
    assert ctx_safe.is_safe_mode()

    ctx_strict = RunContext.create(safety_mode=SafetyMode.STRICT)
    assert ctx_strict.is_safe_mode()


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def test_to_dict_keys():
    ctx = RunContext.create(agent_name="meeting-copilot", intent="extract actions")
    d = ctx.to_dict()
    required = {
        "run_id",
        "trace_id",
        "session_id",
        "agent_name",
        "intent",
        "locale",
        "safety_mode",
        "identity",
        "budget",
        "created_at_iso",
        "elapsed_ms",
        "metadata",
    }
    assert required <= set(d.keys())
    assert "user_sid" not in d
    assert "actor" not in d
    assert "principal_chain" not in d
    assert "agent_identity" not in d
    assert d["agent_name"] == "meeting-copilot"
    assert d["safety_mode"] == "normal"
    assert isinstance(d["budget"], dict)
    assert d["identity"]["active_actor"] == "agent"
    assert "user_sid" not in d["identity"]
    assert "actor" not in d["identity"]


def test_to_dict_is_json_serialisable():  # test-ok: smoke/integration coverage, see surrounding context
    import json

    ctx = RunContext.create(agent_name="test")
    d = ctx.to_dict()
    json.dumps(d)  # must not raise


def test_run_context_attaches_agent_identity_claim():
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    ctx = RunContext(
        agent_name="planner",
        run_id="run_identity",
        session_id="session_identity",
        user_sid="user-123",
    )
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id=ctx.run_id,
        session_id=ctx.session_id,
        principal_chain=[user_principal(ctx.user_sid)],
        scopes=[Scope.TOOLS_READ],
    )

    ctx.attach_agent_identity(claim)
    summary = ctx.agent_identity_summary()
    audit = ctx.agent_identity_audit_metadata()

    assert ctx.agent_identity_claim["sub"] == "agent:secondbrain/planner@0.1.0"
    assert summary["claim_hash"] == claim.claim_hash
    assert summary["subject"] == claim.subject
    assert summary["scopes"] == ["tools:read"]
    assert ctx.principal_chain[0]["id"] == "user-123"
    assert ctx.agent_identity_scopes() == ("tools:read",)
    assert audit["agent_identity_claim_hash"] == claim.claim_hash
    assert audit["agent_identity_subject"] == claim.subject
    assert ctx.to_dict()["identity"]["claim"]["claim_hash"] == claim.claim_hash


def test_run_context_clear_agent_identity():
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    ctx = RunContext(run_id="run_identity")
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id=ctx.run_id,
        scopes=[Scope.TOOLS_READ],
    )

    ctx.attach_agent_identity(claim)
    ctx.clear_agent_identity()

    assert ctx.agent_identity_claim == {}
    assert ctx.agent_identity_summary() == {}


def test_run_context_create_accepts_agent_identity_claim():
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_identity",
        scopes=[Scope.TOOLS_READ],
    )

    ctx = RunContext.create(agent_identity_claim=claim)

    assert ctx.agent_identity_summary()["subject"] == "agent:secondbrain/planner@0.1.0"


def test_run_context_rejects_mismatched_chain_and_claim():
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_identity",
        principal_chain=[user_principal("user-a")],
        scopes=[Scope.TOOLS_READ],
    )

    try:
        RunContext.create(
            principal_chain=[user_principal("user-b")],
            agent_identity_claim=claim,
        )
    except ValueError as exc:
        assert "principal chain" in str(exc)
    else:
        raise AssertionError("expected mismatched identity inputs to fail")
