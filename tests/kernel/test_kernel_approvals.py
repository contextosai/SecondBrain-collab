"""Tests for the tool-approval flow."""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.approvals import (
    AlwaysApproval,
    ApprovalDecision,
    ApprovalPolicy,
    ApprovalRegistry,
    ApprovalTimeout,
    MappingApproval,
    NeverApproval,
    PredicateApproval,
    approval_policy_from,
)
from brain.kernel.run_context import RunContext


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_always_and_never_policies():
    assert await AlwaysApproval().needs_approval(_ctx(), "any", {}) is True
    assert await NeverApproval().needs_approval(_ctx(), "any", {}) is False


@pytest.mark.asyncio
async def test_predicate_policy_sync():
    pol = PredicateApproval(predicate=lambda t, a, c: t.startswith("shell"))
    assert await pol.needs_approval(_ctx(), "shell.exec", {}) is True
    assert await pol.needs_approval(_ctx(), "search", {}) is False


@pytest.mark.asyncio
async def test_predicate_policy_async():
    async def pred(tool, args, ctx):
        await asyncio.sleep(0)
        return tool == "danger"

    pol = PredicateApproval(predicate=pred)
    assert await pol.needs_approval(_ctx(), "danger", {}) is True
    assert await pol.needs_approval(_ctx(), "safe", {}) is False


@pytest.mark.asyncio
async def test_mapping_policy_with_default():
    pol = MappingApproval(rules={"shell.exec": True, "vault.write": True, "*": False})
    assert await pol.needs_approval(_ctx(), "shell.exec", {}) is True
    assert await pol.needs_approval(_ctx(), "vault.write", {}) is True
    assert await pol.needs_approval(_ctx(), "search", {}) is False


@pytest.mark.asyncio
async def test_mapping_policy_accepts_nested_policy():
    pol = MappingApproval(
        rules={"shell.exec": AlwaysApproval(), "default": False, "*": NeverApproval()}
    )
    assert await pol.needs_approval(_ctx(), "shell.exec", {}) is True
    assert await pol.needs_approval(_ctx(), "anything", {}) is False


@pytest.mark.asyncio
async def test_mapping_policy_accepts_predicate_value():
    pol = MappingApproval(
        rules={"writer": lambda t, a, c: a.get("force", False) is True, "*": False}
    )
    assert await pol.needs_approval(_ctx(), "writer", {"force": True}) is True
    assert await pol.needs_approval(_ctx(), "writer", {}) is False


def test_approval_policy_from_coercions():
    assert isinstance(approval_policy_from(True), AlwaysApproval)
    assert isinstance(approval_policy_from(False), NeverApproval)
    assert isinstance(approval_policy_from({"a": True}), MappingApproval)
    assert isinstance(approval_policy_from(lambda t, a, c: True), PredicateApproval)
    existing = AlwaysApproval()
    assert approval_policy_from(existing) is existing


def test_approval_policy_from_rejects_garbage():
    with pytest.raises(TypeError):
        approval_policy_from(42)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_create_then_resolve_then_wait():
    reg = ApprovalRegistry(policy=AlwaysApproval())
    assert await reg.needs_approval(_ctx(), "shell.exec", {}) is True
    req = reg.create_request(tool_name="shell.exec", arguments={"cmd": "ls"})
    assert len(reg.pending()) == 1
    reg.resolve(req.call_id, ApprovalDecision.APPROVE, note="ack")
    response = await reg.wait_for(req.call_id, timeout=1.0)
    assert response.approved is True
    assert response.note == "ack"
    assert reg.pending() == []


@pytest.mark.asyncio
async def test_registry_wait_then_resolve_unblocks():
    reg = ApprovalRegistry()
    req = reg.create_request(tool_name="t", arguments={})

    async def post_decision():
        await asyncio.sleep(0.01)
        reg.resolve(req.call_id, ApprovalDecision.REJECT)

    asyncio.create_task(post_decision())
    response = await reg.wait_for(req.call_id, timeout=1.0)
    assert response.approved is False
    assert response.decision is ApprovalDecision.REJECT


@pytest.mark.asyncio
async def test_registry_wait_times_out():
    reg = ApprovalRegistry()
    req = reg.create_request(tool_name="t", arguments={})
    with pytest.raises(ApprovalTimeout):
        await reg.wait_for(req.call_id, timeout=0.05)


@pytest.mark.asyncio
async def test_registry_rejects_duplicate_call_id():
    reg = ApprovalRegistry()
    reg.create_request(tool_name="t", arguments={}, call_id="c1")
    with pytest.raises(ValueError, match="already exists"):
        reg.create_request(tool_name="t", arguments={}, call_id="c1")


@pytest.mark.asyncio
async def test_registry_get_returns_pending_request():
    reg = ApprovalRegistry()
    req = reg.create_request(tool_name="t", arguments={"a": 1}, call_id="c1")
    assert reg.get("c1") is req
    assert reg.get("missing") is None


@pytest.mark.asyncio
async def test_registry_snapshot_round_trips():
    reg = ApprovalRegistry()
    req = reg.create_request(tool_name="t", arguments={"x": 1}, call_id="c1")
    reg.create_request(tool_name="t2", arguments={}, call_id="c2")
    reg.resolve(req.call_id, ApprovalDecision.APPROVE, note="ok")

    snap = reg.snapshot()
    assert len(snap["pending"]) == 1
    assert len(snap["responses"]) == 1

    reg2 = ApprovalRegistry()
    reg2.load(snap)
    assert {r.call_id for r in reg2.pending()} == {"c2"}
    resp = await reg2.wait_for("c1", timeout=1.0)
    assert resp.approved is True
    assert resp.note == "ok"


@pytest.mark.asyncio
async def test_registry_resolve_unknown_call_raises():
    reg = ApprovalRegistry()
    with pytest.raises(KeyError):
        reg.resolve("missing", ApprovalDecision.APPROVE)


@pytest.mark.asyncio
async def test_custom_policy_subclass():
    class CustomPolicy(ApprovalPolicy):
        async def needs_approval(self, ctx, tool_name, arguments):
            return arguments.get("danger", False)

    reg = ApprovalRegistry(policy=CustomPolicy())
    assert await reg.needs_approval(_ctx(), "t", {"danger": True}) is True
    assert await reg.needs_approval(_ctx(), "t", {}) is False
