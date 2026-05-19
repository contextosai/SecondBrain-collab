"""Tests for the Handoff abstraction."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from brain.kernel.handoff import (
    HandoffInputData,
    default_handoff_tool_name,
    handoff,
    trim_to_user_messages,
)
from brain.kernel.run_context import RunContext


def _ctx() -> RunContext:
    return RunContext(agent_name="caller")


def test_default_tool_name_sanitises():
    assert default_handoff_tool_name("Refund Bot") == "transfer_to_refund_bot"
    assert default_handoff_tool_name("billing-agent") == "transfer_to_billing_agent"


def test_handoff_basic_construction():
    h = handoff(agent_name="refunds", description="Hand off refunds")
    assert h.agent_name == "refunds"
    assert h.tool_name == "transfer_to_refunds"
    assert h.description == "Hand off refunds"
    # No payload → empty strict schema.
    assert h.input_json_schema["type"] == "object"
    assert h.input_json_schema["additionalProperties"] is False
    assert h.input_json_schema["properties"] == {}


def test_tool_name_override():
    h = handoff(agent_name="billing", tool_name_override="escalate_to_billing")
    assert h.tool_name == "escalate_to_billing"


def test_get_transfer_message_returns_json():
    import json

    h = handoff(agent_name="refunds")
    assert json.loads(h.get_transfer_message()) == {"assistant": "refunds"}


@pytest.mark.asyncio
async def test_on_invoke_returns_destination_name():
    h = handoff(agent_name="refunds")
    result = await h.on_invoke(_ctx())
    assert result == "refunds"


@pytest.mark.asyncio
async def test_on_handoff_callback_fires():
    log: list[str] = []

    def cb(ctx):
        log.append(ctx.agent_name)

    h = handoff(agent_name="refunds", on_handoff=cb)
    await h.on_invoke(_ctx())
    assert log == ["caller"]


@pytest.mark.asyncio
async def test_input_type_validates_json_payload():
    class Payload(BaseModel):
        reason: str
        amount: float

    captured: list[Payload] = []

    def cb(ctx, payload: Payload):
        captured.append(payload)

    h = handoff(agent_name="refunds", input_type=Payload, on_handoff=cb)
    schema = h.input_json_schema
    assert "reason" in schema["properties"]
    assert "amount" in schema["properties"]
    assert set(schema["required"]) == {"reason", "amount"}

    await h.on_invoke(_ctx(), '{"reason": "duplicate", "amount": 49.5}')
    assert captured[0].reason == "duplicate"
    assert captured[0].amount == 49.5


@pytest.mark.asyncio
async def test_input_type_requires_json_arguments():
    class Payload(BaseModel):
        reason: str

    h = handoff(agent_name="refunds", input_type=Payload, on_handoff=lambda ctx, p: None)
    with pytest.raises(ValueError, match="requires JSON arguments"):
        await h.on_invoke(_ctx())


def test_input_type_without_on_handoff_rejected():
    class Payload(BaseModel):
        reason: str

    with pytest.raises(ValueError, match="on_handoff is required"):
        handoff(agent_name="refunds", input_type=Payload)


def test_on_handoff_signature_mismatch_rejected():
    class Payload(BaseModel):
        reason: str

    def two_args(ctx, payload):
        pass

    with pytest.raises(ValueError, match="must take 1 argument"):
        handoff(agent_name="refunds", on_handoff=two_args)

    def one_arg(ctx):
        pass

    with pytest.raises(ValueError, match="must take 2 argument"):
        handoff(agent_name="refunds", input_type=Payload, on_handoff=one_arg)


def test_input_type_must_be_basemodel():
    with pytest.raises(TypeError, match="BaseModel"):
        handoff(agent_name="refunds", input_type=dict, on_handoff=lambda ctx, p: None)


@pytest.mark.asyncio
async def test_is_enabled_static_bool():
    h_on = handoff(agent_name="refunds", is_enabled=True)
    h_off = handoff(agent_name="refunds", is_enabled=False)
    assert await h_on.resolve_is_enabled(_ctx(), "caller") is True
    assert await h_off.resolve_is_enabled(_ctx(), "caller") is False


@pytest.mark.asyncio
async def test_is_enabled_dynamic_predicate():
    def predicate(ctx, current_agent):
        return current_agent == "triage"

    h = handoff(agent_name="refunds", is_enabled=predicate)
    assert await h.resolve_is_enabled(_ctx(), "triage") is True
    assert await h.resolve_is_enabled(_ctx(), "support") is False


@pytest.mark.asyncio
async def test_is_enabled_async_predicate():
    async def predicate(ctx, current_agent):
        return True

    h = handoff(agent_name="refunds", is_enabled=predicate)
    assert await h.resolve_is_enabled(_ctx(), "x") is True


@pytest.mark.asyncio
async def test_input_filter_runs():
    data = HandoffInputData(
        history=({"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}),
        pre_handoff_items=(),
        new_items=(),
    )

    def filter_fn(d: HandoffInputData) -> HandoffInputData:
        return d.clone(history=d.history[-1:])

    h = handoff(agent_name="refunds", input_filter=filter_fn)
    filtered = await h.apply_filter(data)
    assert filtered.history == ({"role": "assistant", "content": "b"},)


@pytest.mark.asyncio
async def test_input_filter_can_be_async():
    data = HandoffInputData(history=(), pre_handoff_items=(), new_items=())

    async def filter_fn(d: HandoffInputData) -> HandoffInputData:
        return d.clone(history=({"role": "user", "content": "x"},))

    h = handoff(agent_name="refunds", input_filter=filter_fn)
    filtered = await h.apply_filter(data)
    assert filtered.history[0]["content"] == "x"


@pytest.mark.asyncio
async def test_input_filter_must_return_handoff_input_data():
    h = handoff(agent_name="refunds", input_filter=lambda d: "not a HandoffInputData")
    data = HandoffInputData(history=(), pre_handoff_items=(), new_items=())
    with pytest.raises(TypeError, match="HandoffInputData"):
        await h.apply_filter(data)


def test_trim_to_user_messages_drops_non_user_items():
    data = HandoffInputData(
        history=(
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
            {"role": "tool", "content": "result"},
            {"role": "user", "content": "follow-up"},
        ),
        pre_handoff_items=(),
        new_items=(
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "keep me"},
        ),
    )
    trimmed = trim_to_user_messages(data)
    assert [it["content"] for it in trimmed.history] == ["hi", "follow-up"]
    assert [it["content"] for it in trimmed.new_items] == ["keep me"]


def test_handoff_input_data_clone_preserves_other_fields():
    data = HandoffInputData(history=(1, 2), pre_handoff_items=(3,), new_items=(4,))
    cloned = data.clone(new_items=(5,))
    assert cloned.history == (1, 2)
    assert cloned.pre_handoff_items == (3,)
    assert cloned.new_items == (5,)
