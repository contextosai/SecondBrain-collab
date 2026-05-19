"""Tests for the kernel input/output guardrail abstraction."""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.guardrails import (
    GuardrailResult,
    InputGuardrail,
    InputGuardrailTripwire,
    OutputGuardrail,
    OutputGuardrailTripwire,
    ToolGuardrailAction,
    input_guardrail,
    output_guardrail,
    run_input_guardrails,
    run_output_guardrails,
)
from brain.kernel.run_context import RunContext


def _ctx() -> RunContext:
    return RunContext(agent_name="test_agent")


# ---------------------------------------------------------------------------
# Decorator forms
# ---------------------------------------------------------------------------


def test_input_guardrail_bare_decorator():
    @input_guardrail
    def gr(ctx, agent, payload):
        return GuardrailResult(tripwire_triggered=False, output_info={"len": len(payload)})

    assert isinstance(gr, InputGuardrail)
    assert gr.display_name() == "gr"
    assert gr.run_in_parallel is True


def test_input_guardrail_keyword_decorator():
    @input_guardrail(name="custom", run_in_parallel=False)
    def gr(ctx, agent, payload):
        return GuardrailResult(tripwire_triggered=False)

    assert gr.name == "custom"
    assert gr.run_in_parallel is False
    assert gr.display_name() == "custom"


def test_output_guardrail_bare_decorator():
    @output_guardrail
    def gr(ctx, agent, out):
        return GuardrailResult(tripwire_triggered=False)

    assert isinstance(gr, OutputGuardrail)
    assert gr.display_name() == "gr"


def test_output_guardrail_keyword_decorator():
    @output_guardrail(name="schema_check")
    def gr(ctx, agent, out):
        return GuardrailResult(tripwire_triggered=False)

    assert gr.display_name() == "schema_check"


# ---------------------------------------------------------------------------
# Async/sync duality
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_and_async_guardrails_both_supported():
    @input_guardrail
    def sync_gr(ctx, agent, payload):
        return GuardrailResult(tripwire_triggered=False, output_info={"sync": True})

    @input_guardrail
    async def async_gr(ctx, agent, payload):
        await asyncio.sleep(0)
        return GuardrailResult(tripwire_triggered=False, output_info={"async": True})

    results = await run_input_guardrails([sync_gr, async_gr], _ctx(), "agent", "hi")
    assert len(results) == 2
    info = {r.guardrail.display_name(): r.result.output_info for r in results}
    assert info["sync_gr"] == {"sync": True}
    assert info["async_gr"] == {"async": True}


# ---------------------------------------------------------------------------
# Tripwires
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_input_tripwire_raises_with_run_result_attached():
    @input_guardrail
    def blocker(ctx, agent, payload):
        return GuardrailResult(tripwire_triggered=True, output_info={"reason": "blocked"})

    with pytest.raises(InputGuardrailTripwire) as exc_info:
        await run_input_guardrails([blocker], _ctx(), "agent", "evil")
    assert exc_info.value.result.output_info == {"reason": "blocked"}
    assert exc_info.value.run_result.guardrail.display_name() == "blocker"


@pytest.mark.asyncio
async def test_input_tripwire_can_be_suppressed():
    @input_guardrail
    def blocker(ctx, agent, payload):
        return GuardrailResult(tripwire_triggered=True)

    results = await run_input_guardrails([blocker], _ctx(), "agent", "payload", raise_on_trip=False)
    assert results[0].result.tripwire_triggered is True


@pytest.mark.asyncio
async def test_output_tripwire_raises_with_agent_output_attached():
    @output_guardrail
    def blocker(ctx, agent, out):
        return GuardrailResult(tripwire_triggered=True)

    with pytest.raises(OutputGuardrailTripwire) as exc_info:
        await run_output_guardrails([blocker], _ctx(), "agent", "bad output")
    assert exc_info.value.run_result.agent_output == "bad output"


@pytest.mark.asyncio
async def test_empty_guardrail_list_returns_empty():
    assert await run_input_guardrails([], _ctx(), "a", "x") == []
    assert await run_output_guardrails([], _ctx(), "a", "x") == []


@pytest.mark.asyncio
async def test_invalid_return_type_raises_typeerror():
    @input_guardrail
    def bad(ctx, agent, payload):
        return "not a GuardrailResult"

    with pytest.raises(TypeError, match="expected GuardrailResult"):
        await run_input_guardrails([bad], _ctx(), "agent", "x")


# ---------------------------------------------------------------------------
# Tool guardrail actions
# ---------------------------------------------------------------------------


def test_tool_guardrail_action_factories():
    allow = ToolGuardrailAction.allow(tag="ok")
    assert allow.is_allow and allow.metadata == {"tag": "ok"}

    reject = ToolGuardrailAction.reject_with("nope", reason="pii")
    assert reject.is_reject_content
    assert reject.rejection_message == "nope"
    assert reject.metadata == {"reason": "pii"}

    raise_ex = ToolGuardrailAction.raise_exception(reason="quota")
    assert raise_ex.is_raise_exception
    assert raise_ex.reason == "quota"
