"""Slice 20 failed handoff transcript regressions."""

from __future__ import annotations

from typing import Any

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.handoff import handoff
from brain.kernel.runner import ModelReply, ModelToolCall, Runner


def _provider_messages_for(items_list):
    """Helper: serialize a kernel transcript to provider-shape messages."""
    from brain.kernel.anthropic_adapter import items_to_provider_messages

    return items_to_provider_messages(items_list, system_prompt=None)


@pytest.mark.asyncio
async def test_failed_handoff_writes_paired_tool_call_and_output():
    """No orphan ``role: tool`` after an invalid-payload handoff."""

    from pydantic import BaseModel

    class _Reason(BaseModel):
        reason: str

    async def _noop(ctx, payload):
        return None

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_type=_Reason, on_handoff=_noop)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    result = await Runner.run(source, "hi", model_call_fn=model, agent_registry={"refunds": target})
    # Serialize the transcript through the adapter and inspect the message
    # shape the next provider request would actually carry.
    messages = _provider_messages_for(result.items)
    roles = [m["role"] for m in messages]
    # The failed-handoff turn must produce an assistant_tool_calls block
    # immediately followed by the matching tool message.
    assert "assistant_tool_calls" in roles, roles
    atc_idx = roles.index("assistant_tool_calls")
    assert roles[atc_idx + 1] == "tool", roles
    # No orphan tool message anywhere — every ``tool`` role must be preceded
    # by an ``assistant_tool_calls`` role.
    for i, role in enumerate(roles):
        if role == "tool":
            assert i > 0 and roles[i - 1] == "assistant_tool_calls", (i, roles)


@pytest.mark.asyncio
async def test_disabled_handoff_writes_paired_tool_call_and_output():
    """Same pairing requirement on the ``is_enabled=False`` branch."""

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", is_enabled=False)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    result = await Runner.run(source, "hi", model_call_fn=model, agent_registry={"refunds": target})
    messages = _provider_messages_for(result.items)
    roles = [m["role"] for m in messages]
    # The is_enabled=False branch is short-circuited *before* it even calls
    # resolve_is_enabled if the adapter skipped the handoff from the schema;
    # but the runner branch is exercised independently when the model emits
    # the tool name anyway. Either way, no orphan tool message.
    for i, role in enumerate(roles):
        if role == "tool":
            assert i > 0 and roles[i - 1] == "assistant_tool_calls", (i, roles)


@pytest.mark.asyncio
async def test_unknown_target_handoff_writes_paired_tool_call_and_output():
    """Unknown-agent branch also writes a well-formed call+output pair."""

    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds")],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    # Empty registry — no "refunds" target.
    result = await Runner.run(source, "hi", model_call_fn=model, agent_registry={})
    messages = _provider_messages_for(result.items)
    roles = [m["role"] for m in messages]
    assert "assistant_tool_calls" in roles, roles
    atc_idx = roles.index("assistant_tool_calls")
    assert roles[atc_idx + 1] == "tool", roles
    # The tool block carries the unknown-agent error string.
    tool_msg = messages[atc_idx + 1]
    assert "unknown agent" in tool_msg["content"], tool_msg


@pytest.mark.asyncio
async def test_empty_dict_handoff_payload_validates_for_all_default_model():
    """A model with all-default fields must accept ``{}`` as a valid payload."""

    from pydantic import BaseModel

    class _AllDefault(BaseModel):
        reason: str = "unspecified"
        urgent: bool = False

    fired: list[Any] = []

    async def _on_handoff(ctx, payload):
        fired.append(payload)

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_type=_AllDefault, on_handoff=_on_handoff)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[
                    # The model emits ``{}`` — every field has a default,
                    # so the payload is valid.
                    ModelToolCall(name="transfer_to_refunds", arguments={}, call_id="h1")
                ],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    result = await Runner.run(
        source, "refund pls", model_call_fn=model, agent_registry={"refunds": target}
    )
    # Swap succeeded — payload was parsed as defaults, not rejected.
    assert result.last_agent == "refunds"
    assert len(fired) == 1
    assert fired[0].reason == "unspecified"
    assert fired[0].urgent is False
