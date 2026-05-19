"""Tests for the AgentDefinition bundle."""

from __future__ import annotations

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.guardrails import GuardrailResult, input_guardrail, output_guardrail
from brain.kernel.handoff import handoff
from brain.kernel.lifecycle import AgentHooks
from brain.kernel.model_settings import ModelSettings
from brain.kernel.output_schema import AgentOutputSchema
from brain.kernel.run_context import RunContext


def _ctx() -> RunContext:
    return RunContext(agent_name="caller")


def test_minimal_definition():
    a = AgentDefinition(name="x")
    assert a.name == "x"
    assert a.instructions is None
    assert a.tools == []
    assert a.handoffs == []
    assert a.model_settings == ModelSettings()


def test_string_instructions_pass_through():
    import asyncio

    a = AgentDefinition(name="x", instructions="be helpful")
    result = asyncio.run(a.resolve_instructions(_ctx()))
    assert result == "be helpful"


@pytest.mark.asyncio
async def test_callable_instructions_invoked_with_ctx_and_name():
    captured: list[tuple] = []

    def make_prompt(ctx, name):
        captured.append((ctx.agent_name, name))
        return f"acting as {name}"

    a = AgentDefinition(name="researcher", instructions=make_prompt)
    result = await a.resolve_instructions(_ctx())
    assert result == "acting as researcher"
    assert captured == [("caller", "researcher")]


@pytest.mark.asyncio
async def test_async_callable_instructions_awaited():
    async def make(ctx, name):
        return f"async {name}"

    a = AgentDefinition(name="x", instructions=make)
    assert await a.resolve_instructions(_ctx()) == "async x"


@pytest.mark.asyncio
async def test_none_instructions_returns_none():
    a = AgentDefinition(name="x")
    assert await a.resolve_instructions(_ctx()) is None


@pytest.mark.asyncio
async def test_bad_instructions_callable_rejected():
    def returns_int(ctx, name):
        return 42

    a = AgentDefinition(name="x", instructions=returns_int)
    with pytest.raises(TypeError, match="expected str"):
        await a.resolve_instructions(_ctx())


@pytest.mark.asyncio
async def test_non_callable_non_string_instructions_rejected():
    a = AgentDefinition(name="x", instructions=42)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="must be str, callable, or None"):
        await a.resolve_instructions(_ctx())


def test_handoff_for_lookup():
    refunds = handoff(agent_name="refunds")
    billing = handoff(agent_name="billing")
    a = AgentDefinition(name="triage", handoffs=[refunds, billing])
    assert a.handoff_for("refunds") is refunds
    assert a.handoff_for("billing") is billing
    assert a.handoff_for("missing") is None


def test_with_overrides_replaces_fields():
    a = AgentDefinition(name="x", model="claude-haiku")
    b = a.with_overrides(model="claude-sonnet", instructions="updated")
    assert b.name == "x"
    assert b.model == "claude-sonnet"
    assert b.instructions == "updated"
    # Original is unchanged.
    assert a.model == "claude-haiku"
    assert a.instructions is None


def test_clone_returns_shallow_copy():
    a = AgentDefinition(name="x", tools=["a", "b"])
    b = a.clone()
    assert b == a
    assert b is not a


def test_bundles_guardrails_and_hooks():
    @input_guardrail
    def ig(ctx, agent, payload):
        return GuardrailResult(tripwire_triggered=False)

    @output_guardrail
    def og(ctx, agent, out):
        return GuardrailResult(tripwire_triggered=False)

    class _Hooks(AgentHooks):
        pass

    hooks = _Hooks()
    a = AgentDefinition(
        name="x",
        input_guardrails=[ig],
        output_guardrails=[og],
        hooks=hooks,
        output_schema=AgentOutputSchema(str),
    )
    assert a.input_guardrails == [ig]
    assert a.output_guardrails == [og]
    assert a.hooks is hooks
    assert a.output_schema.is_plain_text()


def test_metadata_is_arbitrary_bag():
    a = AgentDefinition(name="x", metadata={"team": "platform", "version": 3})
    assert a.metadata["team"] == "platform"
