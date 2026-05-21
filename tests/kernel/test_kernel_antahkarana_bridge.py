"""Tests for the antahkarana ↔ kernel bridge."""

from __future__ import annotations

import pytest

from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.antahkarana_bridge import (
    AntahkaranaHooks,
    sabha_consensus_guardrail,
    viveka_input_guardrail,
    viveka_output_guardrail,
    wrap_handoff_with_sabha_consensus,
)
from brain.kernel.guardrails import (
    InputGuardrailTripwire,
    OutputGuardrailTripwire,
    run_input_guardrails,
    run_output_guardrails,
)
from brain.kernel.handoff import handoff
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelReply, Runner, RunnerConfig


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


# ---------------------------------------------------------------------------
# FakeStack
# ---------------------------------------------------------------------------


class _FakeStack:
    """Records every impulse; replies with configurable outcomes per layer."""

    def __init__(self, outcomes: dict[LayerID, str] | None = None) -> None:
        self.outcomes = outcomes or {}
        self.received: list[Impulse] = []
        self.confidence = 0.9

    def send(self, impulse: Impulse, ctx=None) -> Impression:
        self.received.append(impulse)
        outcome = self.outcomes.get(impulse.target, "accepted")
        return Impression(
            impulse_id=impulse.impulse_id,
            layer=impulse.target,
            outcome=outcome,
            residue={"echo": impulse.kind},
            confidence=self.confidence,
        )


# ---------------------------------------------------------------------------
# AntahkaranaHooks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hooks_emit_run_start_with_indriya_source():
    stack = _FakeStack()
    hooks = AntahkaranaHooks(stack)
    await hooks.on_run_start(_ctx(), "agent", "hello")
    assert len(stack.received) == 1
    imp = stack.received[0]
    assert imp.source == LayerID.INDRIYA
    assert imp.target == LayerID.MANAS
    assert imp.kind == "run_start"
    assert imp.payload["agent"] == "agent"


@pytest.mark.asyncio
async def test_hooks_route_tool_calls_to_karma_witness():
    stack = _FakeStack()
    hooks = AntahkaranaHooks(stack)
    await hooks.on_tool_start(_ctx(), "a", "search", {"q": "x"})
    await hooks.on_tool_end(_ctx(), "a", "search", "result")
    starts = [i for i in stack.received if i.kind == "tool_start"]
    ends = [i for i in stack.received if i.kind == "tool_end"]
    assert len(starts) == 1 and starts[0].source == LayerID.KARMA
    assert len(ends) == 1 and ends[0].source == LayerID.KARMA
    assert starts[0].target == LayerID.ATMAN
    assert starts[0].payload["runtime_route"]["target_display_name"] == "Witness/Sakshi"


@pytest.mark.asyncio
async def test_hooks_route_guardrail_to_viveka():
    stack = _FakeStack()
    hooks = AntahkaranaHooks(stack)
    await hooks.on_guardrail_tripped(_ctx(), "a", "gr1", {"why": "pii"})
    [imp] = [i for i in stack.received if i.kind == "guardrail_trip"]
    assert imp.source == LayerID.VIVEKA


@pytest.mark.asyncio
async def test_hooks_swallow_stack_errors_by_default():  # test-ok: smoke/integration coverage, see surrounding context
    class _BrokenStack:
        def send(self, impulse, ctx=None):
            raise RuntimeError("db down")

    hooks = AntahkaranaHooks(_BrokenStack())
    # Should not raise.
    await hooks.on_tool_start(_ctx(), "a", "t", {})


@pytest.mark.asyncio
async def test_hooks_raise_when_suppress_errors_false():
    class _BrokenStack:
        def send(self, impulse, ctx=None):
            raise RuntimeError("db down")

    hooks = AntahkaranaHooks(_BrokenStack(), suppress_errors=False)
    with pytest.raises(RuntimeError, match="db down"):
        await hooks.on_tool_start(_ctx(), "a", "t", {})


@pytest.mark.asyncio
async def test_hooks_route_handoff_to_sabha():
    stack = _FakeStack()
    hooks = AntahkaranaHooks(stack)
    await hooks.on_handoff(_ctx(), "a", "b")
    [imp] = [i for i in stack.received if i.kind == "handoff"]
    assert imp.source == LayerID.SABHA


@pytest.mark.asyncio
async def test_hooks_collect_impressions_for_inspection():
    stack = _FakeStack()
    hooks = AntahkaranaHooks(stack)
    await hooks.on_run_start(_ctx(), "a", "hi")
    await hooks.on_run_end(_ctx(), "a", "ok")
    assert len(hooks.emitted) == 2
    assert hooks.emitted[0].outcome == "accepted"


@pytest.mark.asyncio
async def test_custom_routing_table_override():
    stack = _FakeStack()
    from brain.antahkarana.contracts import Vritti

    hooks = AntahkaranaHooks(
        stack,
        targets={"tool_start": (LayerID.INDRIYA, LayerID.BUDDHI, Vritti.VIKALPA)},
    )
    await hooks.on_tool_start(_ctx(), "a", "t", {})
    imp = stack.received[0]
    assert imp.source == LayerID.INDRIYA
    assert imp.target == LayerID.BUDDHI


# ---------------------------------------------------------------------------
# Viveka guardrails
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_viveka_input_guardrail_passes_when_accepted():
    stack = _FakeStack(outcomes={LayerID.VIVEKA: "accepted"})
    guardrail = viveka_input_guardrail(stack)
    results = await run_input_guardrails([guardrail], _ctx(), "agent", "safe prompt")
    assert results[0].result.tripwire_triggered is False
    assert results[0].result.output_info["viveka_outcome"] == "accepted"


@pytest.mark.asyncio
async def test_viveka_input_guardrail_trips_on_rejection():
    stack = _FakeStack(outcomes={LayerID.VIVEKA: "rejected"})
    guardrail = viveka_input_guardrail(stack)
    with pytest.raises(InputGuardrailTripwire) as exc_info:
        await run_input_guardrails([guardrail], _ctx(), "agent", "bad")
    assert exc_info.value.result.output_info["viveka_outcome"] == "rejected"


@pytest.mark.asyncio
async def test_viveka_deferred_outcome_does_not_trip():
    stack = _FakeStack(outcomes={LayerID.VIVEKA: "deferred"})
    guardrail = viveka_input_guardrail(stack)
    results = await run_input_guardrails([guardrail], _ctx(), "agent", "x")
    assert results[0].result.tripwire_triggered is False


@pytest.mark.asyncio
async def test_viveka_custom_rejection_outcomes():
    stack = _FakeStack(outcomes={LayerID.VIVEKA: "deferred"})
    guardrail = viveka_input_guardrail(
        stack, rejection_outcomes=frozenset({"rejected", "deferred"})
    )
    with pytest.raises(InputGuardrailTripwire):
        await run_input_guardrails([guardrail], _ctx(), "agent", "x")


@pytest.mark.asyncio
async def test_viveka_output_guardrail_trips_on_rejection():
    stack = _FakeStack(outcomes={LayerID.VIVEKA: "rejected"})
    guardrail = viveka_output_guardrail(stack)
    with pytest.raises(OutputGuardrailTripwire):
        await run_output_guardrails([guardrail], _ctx(), "agent", "BAD")


@pytest.mark.asyncio
async def test_viveka_input_guardrail_sends_input_check_kind():
    stack = _FakeStack()
    guardrail = viveka_input_guardrail(stack)
    await run_input_guardrails([guardrail], _ctx(), "agent", "x")
    assert stack.received[0].kind == "input_check"
    assert stack.received[0].target == LayerID.VIVEKA


# ---------------------------------------------------------------------------
# Sabha consensus
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sabha_consensus_guardrail_passes_on_accepted():
    stack = _FakeStack(outcomes={LayerID.SABHA: "accepted"})
    guardrail = sabha_consensus_guardrail(stack)
    results = await run_input_guardrails([guardrail], _ctx(), "agent", "x")
    assert results[0].result.tripwire_triggered is False


@pytest.mark.asyncio
async def test_sabha_consensus_guardrail_trips_when_not_accepted():
    stack = _FakeStack(outcomes={LayerID.SABHA: "deferred"})
    guardrail = sabha_consensus_guardrail(stack)
    with pytest.raises(InputGuardrailTripwire):
        await run_input_guardrails([guardrail], _ctx(), "agent", "x")


@pytest.mark.asyncio
async def test_sabha_consensus_custom_predicate():
    stack = _FakeStack(outcomes={LayerID.SABHA: "accepted"})
    stack.confidence = 0.3
    guardrail = sabha_consensus_guardrail(
        stack, accept_when=lambda impression: impression.confidence >= 0.8
    )
    with pytest.raises(InputGuardrailTripwire):
        await run_input_guardrails([guardrail], _ctx(), "agent", "x")


@pytest.mark.asyncio
async def test_wrap_handoff_with_sabha_returns_handoff_with_dynamic_enable():
    stack = _FakeStack(outcomes={LayerID.SABHA: "accepted"})
    h = handoff(agent_name="refunds")
    wrapped = wrap_handoff_with_sabha_consensus(h, stack)
    assert await wrapped.resolve_is_enabled(_ctx(), "triage") is True
    assert stack.received[0].kind == "handoff_consent"


@pytest.mark.asyncio
async def test_sabha_wrap_disables_when_council_rejects():
    stack = _FakeStack(outcomes={LayerID.SABHA: "deferred"})
    h = handoff(agent_name="refunds")
    wrapped = wrap_handoff_with_sabha_consensus(h, stack)
    assert await wrapped.resolve_is_enabled(_ctx(), "triage") is False


@pytest.mark.asyncio
async def test_sabha_wrap_respects_prior_is_enabled_false():
    stack = _FakeStack(outcomes={LayerID.SABHA: "accepted"})
    h = handoff(agent_name="refunds", is_enabled=False)
    wrapped = wrap_handoff_with_sabha_consensus(h, stack)
    # Prior gate said False — sabha is never consulted.
    assert await wrapped.resolve_is_enabled(_ctx(), "triage") is False
    assert stack.received == []


# ---------------------------------------------------------------------------
# End-to-end through Runner
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_with_antahkarana_hooks_emits_full_lifecycle():
    stack = _FakeStack()
    config = RunnerConfig(hooks=AntahkaranaHooks(stack))

    async def model(ctx, agent, items):
        return ModelReply(content="hi")

    agent = AgentDefinition(name="echo", instructions="be helpful")
    result = await Runner.run(agent, "hello", model_call_fn=model, config=config)
    assert result.final_output == "hi"
    kinds = {imp.kind for imp in stack.received}
    assert {"run_start", "agent_start", "llm_start", "llm_end", "agent_end", "run_end"} <= kinds


@pytest.mark.asyncio
async def test_runner_with_viveka_blocks_run_end_to_end():
    stack = _FakeStack(outcomes={LayerID.VIVEKA: "rejected"})
    agent = AgentDefinition(
        name="a",
        input_guardrails=[viveka_input_guardrail(stack)],
    )

    async def model(ctx, agent, items):
        return ModelReply(content="should not reach")

    result = await Runner.run(agent, "danger", model_call_fn=model)
    assert result.error and "viveka_input" in result.error
