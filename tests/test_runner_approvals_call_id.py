"""ApprovalRegistry call_id keying + session-bound audit emission (Wave 2 / Sprint 1 #5).

The approval surface keys pending entries by ``(call_id, tool_name)``.
Two simultaneous calls of the same tool with different call_ids must
yield two independent pending records that wake up independently.

When a session is attached every gated call writes a paired
``ApprovalRequestItem`` + ``ApprovalDecisionItem`` with envelope
``source="approval"``. The pair shares a ``call_id`` so
:func:`pair_approvals` can reconstruct the audit trail.

These tests also pin down the back-compat surface: pre-Wave-2
snapshots (no ``tool_name`` on response rows) must round-trip
tolerantly, and legacy Mapping callables with the ``(name, args, ctx)``
signature must keep working unchanged.
"""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.approvals import (
    AlwaysApproval,
    ApprovalDecision,
    ApprovalRegistry,
    MappingApproval,
    NeverApproval,
)
from brain.kernel.items import ApprovalDecisionItem, ApprovalRequestItem, pair_approvals
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelReply, ModelToolCall, Runner, RunnerConfig
from brain.kernel.session import InMemorySession
from brain.kernel.tool import tool


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


def _model_returns(*replies: ModelReply):
    seq = list(replies)
    idx = {"n": 0}

    async def fn(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    return fn


# ---------------------------------------------------------------------------
# call_id keying — independent pending entries
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_calls_same_tool_different_call_ids_are_independent():
    reg = ApprovalRegistry(policy=AlwaysApproval())
    reg.create_request(tool_name="t", arguments={}, call_id="c1")
    reg.create_request(tool_name="t", arguments={}, call_id="c2")

    # Approving c1 must not unblock c2.
    reg.resolve("c1", ApprovalDecision.APPROVE, tool_name="t")
    response1 = await reg.wait_for("c1", timeout=0.5, tool_name="t")
    assert response1.approved is True

    pending = reg.pending()
    assert {p.call_id for p in pending} == {"c2"}


@pytest.mark.asyncio
async def test_same_call_id_two_different_tools_disambiguates_by_tool_name():
    """Pathological upstream sends the same call_id for two tools — we
    must still address each independently via ``tool_name``."""
    reg = ApprovalRegistry(policy=AlwaysApproval())
    reg.create_request(tool_name="t1", arguments={}, call_id="dup")
    reg.create_request(tool_name="t2", arguments={}, call_id="dup")

    assert len(reg.pending()) == 2
    reg.resolve("dup", ApprovalDecision.APPROVE, tool_name="t1")
    # call_id-only resolve would now be ambiguous, but tool-disambiguated
    # version still works.
    reg.resolve("dup", ApprovalDecision.REJECT, tool_name="t2", note="nope")
    r1 = await reg.wait_for("dup", tool_name="t1", timeout=0.5)
    r2 = await reg.wait_for("dup", tool_name="t2", timeout=0.5)
    assert r1.approved is True
    assert r2.approved is False
    assert r2.note == "nope"


@pytest.mark.asyncio
async def test_call_id_only_resolve_is_ambiguous_when_tools_clash():
    reg = ApprovalRegistry()
    reg.create_request(tool_name="t1", arguments={}, call_id="dup")
    reg.create_request(tool_name="t2", arguments={}, call_id="dup")
    with pytest.raises(KeyError, match="ambiguous"):
        reg.resolve("dup", ApprovalDecision.APPROVE)


@pytest.mark.asyncio
async def test_duplicate_call_id_and_tool_raises():
    reg = ApprovalRegistry()
    reg.create_request(tool_name="t", arguments={}, call_id="c1")
    with pytest.raises(ValueError, match="already exists"):
        reg.create_request(tool_name="t", arguments={}, call_id="c1")


# ---------------------------------------------------------------------------
# Session-bound audit emission
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_approval_request_and_decision_emitted_with_source_approval():
    @tool(needs_approval=True)
    def dangerous() -> str:
        """destructive."""
        return "did it"

    agent = AgentDefinition(name="a", tools=[dangerous])
    session = InMemorySession("approval-s1")
    approvals = ApprovalRegistry(policy=AlwaysApproval())

    async def approve():
        # Wait until the registry sees the request, then approve.
        for _ in range(50):
            if approvals.get("c1", "dangerous") is not None:
                approvals.resolve("c1", ApprovalDecision.APPROVE, tool_name="dangerous")
                return
            await asyncio.sleep(0.005)

    asyncio.create_task(approve())
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="dangerous", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    await Runner.run(
        agent, "go", model_call_fn=model, session=session, config=RunnerConfig(approvals=approvals)
    )

    enveloped = await session.get_enveloped()
    reqs = [env for env in enveloped if isinstance(env.item, ApprovalRequestItem)]
    decs = [env for env in enveloped if isinstance(env.item, ApprovalDecisionItem)]
    assert len(reqs) == 1
    assert len(decs) == 1
    assert reqs[0].envelope.source == "approval"
    assert decs[0].envelope.source == "approval"
    assert reqs[0].item.call_id == decs[0].item.call_id == "c1"
    assert decs[0].item.approved is True
    assert decs[0].item.approver == "user"


@pytest.mark.asyncio
async def test_rejected_approval_emits_decision_with_approved_false():
    @tool(needs_approval=True)
    def dangerous() -> str:
        """destructive."""
        return "did it"

    agent = AgentDefinition(name="a", tools=[dangerous])
    session = InMemorySession("approval-s2")
    approvals = ApprovalRegistry(policy=AlwaysApproval())

    async def reject():
        for _ in range(50):
            if approvals.get("c1", "dangerous") is not None:
                approvals.resolve(
                    "c1",
                    ApprovalDecision.REJECT,
                    note="no thanks",
                    tool_name="dangerous",
                )
                return
            await asyncio.sleep(0.005)

    asyncio.create_task(reject())
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="dangerous", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    await Runner.run(
        agent, "go", model_call_fn=model, session=session, config=RunnerConfig(approvals=approvals)
    )
    enveloped = await session.get_enveloped()
    dec = next(env.item for env in enveloped if isinstance(env.item, ApprovalDecisionItem))
    assert dec.approved is False
    assert dec.reason == "no thanks"


@pytest.mark.asyncio
async def test_pair_approvals_helper_links_request_to_decision():
    """The audit-log invariant pair_approvals expects to hold."""

    @tool(needs_approval=True)
    def dangerous() -> str:
        """destructive."""
        return "did it"

    agent = AgentDefinition(name="a", tools=[dangerous])
    session = InMemorySession("approval-s3")
    approvals = ApprovalRegistry(policy=AlwaysApproval())

    async def approve():
        for _ in range(50):
            if approvals.get("c1", "dangerous") is not None:
                approvals.resolve("c1", ApprovalDecision.APPROVE, tool_name="dangerous")
                return
            await asyncio.sleep(0.005)

    asyncio.create_task(approve())
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="dangerous", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    await Runner.run(
        agent, "go", model_call_fn=model, session=session, config=RunnerConfig(approvals=approvals)
    )
    enveloped = await session.get_enveloped()
    items = [env.item for env in enveloped]
    pairs = pair_approvals(items)
    assert len(pairs) == 1
    req, dec = pairs[0]
    assert dec is not None
    assert req.call_id == dec.call_id


@pytest.mark.asyncio
async def test_no_emission_when_no_session_attached():
    """The registry must stay a pure in-memory coordinator without a session."""

    @tool(needs_approval=True)
    def dangerous() -> str:
        """destructive."""
        return "did it"

    agent = AgentDefinition(name="a", tools=[dangerous])
    approvals = ApprovalRegistry(policy=AlwaysApproval())

    async def approve():
        for _ in range(50):
            if approvals.get("c1", "dangerous") is not None:
                approvals.resolve("c1", ApprovalDecision.APPROVE, tool_name="dangerous")
                return
            await asyncio.sleep(0.005)

    asyncio.create_task(approve())
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="dangerous", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    # No session = no emission target. Should not raise.
    result = await Runner.run(
        agent, "go", model_call_fn=model, config=RunnerConfig(approvals=approvals)
    )
    assert result.error is None


# ---------------------------------------------------------------------------
# Mapping callable signature back-compat
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mapping_with_bool_values_still_works_unchanged():
    pol = MappingApproval(rules={"shell.exec": True, "*": False})
    assert await pol.needs_approval(_ctx(), "shell.exec", {}) is True
    assert await pol.needs_approval(_ctx(), "anything", {}) is False


@pytest.mark.asyncio
async def test_mapping_with_legacy_3arg_callable_keeps_working():
    """A pre-Wave-2 callable expects (tool_name, args, ctx)."""
    captured = {}

    def legacy(tool_name, args, ctx):
        captured["tool_name"] = tool_name
        captured["args"] = args
        return True

    pol = MappingApproval(rules={"writer": legacy, "*": False})
    assert await pol.needs_approval(_ctx(), "writer", {"x": 1}) is True
    assert captured == {"tool_name": "writer", "args": {"x": 1}}


@pytest.mark.asyncio
async def test_mapping_with_4arg_callable_receives_call_id_none():
    """The new signature includes call_id; outside `.request` it's None."""
    captured = {}

    def newshape(call_id, tool_name, args, ctx):
        captured["call_id"] = call_id
        captured["tool_name"] = tool_name
        return True

    pol = MappingApproval(rules={"writer": newshape, "*": False})
    assert await pol.needs_approval(_ctx(), "writer", {}) is True
    # MappingApproval.needs_approval passes call_id=None — the new
    # surface threads it through only from `.request`.
    assert captured == {"call_id": None, "tool_name": "writer"}


@pytest.mark.asyncio
async def test_variadic_callable_routes_through_new_signature():
    """*args callables play safe — they receive the full Wave-2 shape."""
    captured = {}

    def varargs(*args):
        captured["argc"] = len(args)
        return True

    pol = MappingApproval(rules={"writer": varargs, "*": False})
    await pol.needs_approval(_ctx(), "writer", {})
    # Wave 2 (4-arg) signature wins for variadic.
    assert captured == {"argc": 4}


# ---------------------------------------------------------------------------
# Snapshot/load round-trips
# ---------------------------------------------------------------------------


def test_snapshot_round_trips_call_id_and_tool_name():
    reg = ApprovalRegistry()
    reg.create_request(tool_name="t1", arguments={"x": 1}, call_id="c1")
    reg.create_request(tool_name="t2", arguments={}, call_id="c1")  # same call_id, different tool
    reg.resolve("c1", ApprovalDecision.APPROVE, tool_name="t1", note="ok")

    snap = reg.snapshot()
    assert snap["schema_version"] == 2

    reg2 = ApprovalRegistry()
    reg2.load(snap)
    pending = reg2.pending()
    assert len(pending) == 1
    assert pending[0].tool_name == "t2"
    assert pending[0].call_id == "c1"


@pytest.mark.asyncio
async def test_pre_wave2_snapshot_load_warns_but_tolerates():
    """Legacy snapshots had no ``tool_name`` on response rows."""
    legacy_snap = {
        "pending": [],
        "responses": [
            {"call_id": "c1", "decision": "approve", "note": "ok"},
        ],
    }
    reg = ApprovalRegistry()
    reg.load(legacy_snap)  # warns; tolerated.
    # Resolving such a response by call_id-only should still find it
    # under the "<legacy>" sentinel tool name.
    resp = await reg.wait_for("c1", timeout=0.1, tool_name="<legacy>")
    assert resp.approved is True


# ---------------------------------------------------------------------------
# Never policy short-circuit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_never_policy_emits_no_audit_row():
    @tool(needs_approval=True)
    def dangerous() -> str:
        """destructive."""
        return "did it"

    agent = AgentDefinition(name="a", tools=[dangerous])
    session = InMemorySession("approval-s4")
    # NeverApproval => needs_approval returns False => no emission.
    approvals = ApprovalRegistry(policy=NeverApproval())
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="dangerous", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    await Runner.run(
        agent, "go", model_call_fn=model, session=session, config=RunnerConfig(approvals=approvals)
    )
    enveloped = await session.get_enveloped()
    reqs = [env for env in enveloped if isinstance(env.item, ApprovalRequestItem)]
    decs = [env for env in enveloped if isinstance(env.item, ApprovalDecisionItem)]
    # NeverApproval (the *policy*) means "tool doesn't require approval".
    # The tool's needs_approval still returns True, so the gate fires.
    # But the registry's needs_approval (policy.needs_approval) is False,
    # so .request short-circuits without emitting.
    assert reqs == []
    assert decs == []
