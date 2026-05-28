"""Handoff swap emits AgentMetadataItem (+ TurnContextItem if changed) on the new agent.

A handoff is an agent transition. After Wave 2 the runner emits, with
``source="handoff"``, the new agent's identity snapshot and a fresh
TurnContextItem when the loadout the model will now see has materially
changed (different model, safety mode, etc.). The pre-existing
HandoffItem stays untouched — it's the human-facing "edge" of the
agent graph; the AgentMetadataItem is the *node* the audit log
references.
"""

from __future__ import annotations

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.handoff import handoff
from brain.kernel.items import (
    AgentMetadataItem,
    HandoffItem,
    TurnContextItem,
)
from brain.kernel.runner import ModelReply, ModelToolCall, Runner
from brain.kernel.session import InMemorySession
from brain.kernel.tool import tool


def _model_returns(*replies: ModelReply):
    seq = list(replies)
    idx = {"n": 0}

    async def fn(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    return fn


@pytest.mark.asyncio
async def test_handoff_emits_agent_metadata_for_new_agent_with_source_handoff():
    parent = AgentDefinition(
        name="parent",
        instructions="parent",
        handoffs=[handoff("child")],
    )
    child = AgentDefinition(name="child", instructions="child instructions")
    session = InMemorySession("handoff-s1")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_child", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(
        parent, "go", model_call_fn=model, session=session, agent_registry={"child": child}
    )

    enveloped = await session.get_enveloped()
    handoff_metas = [
        env
        for env in enveloped
        if isinstance(env.item, AgentMetadataItem) and env.envelope.source == "handoff"
    ]
    assert len(handoff_metas) == 1
    assert handoff_metas[0].item.agent_name == "child"
    assert handoff_metas[0].item.agent_instructions == "child instructions"


@pytest.mark.asyncio
async def test_handoff_item_continues_to_be_emitted_in_transcript():
    """The legacy HandoffItem must still appear in the run result items list."""
    parent = AgentDefinition(name="parent", handoffs=[handoff("child")])
    child = AgentDefinition(name="child", instructions="child")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_child", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    result = await Runner.run(parent, "go", model_call_fn=model, agent_registry={"child": child})
    assert any(isinstance(it, HandoffItem) for it in result.items)


@pytest.mark.asyncio
async def test_handoff_emits_turn_context_when_model_changes():
    """A handoff to a differently-modelled agent must re-emit TurnContextItem."""
    parent = AgentDefinition(name="parent", model="parent-model", handoffs=[handoff("child")])
    child = AgentDefinition(name="child", model="child-model", instructions="x")
    session = InMemorySession("handoff-s2")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_child", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(
        parent, "go", model_call_fn=model, session=session, agent_registry={"child": child}
    )
    enveloped = await session.get_enveloped()
    handoff_ctxs = [
        env
        for env in enveloped
        if isinstance(env.item, TurnContextItem) and env.envelope.source == "handoff"
    ]
    assert len(handoff_ctxs) == 1
    assert handoff_ctxs[0].item.model == "child-model"


@pytest.mark.asyncio
async def test_handoff_omits_turn_context_when_loadout_unchanged():
    """When both agents share the same model, the TurnContextItem snapshot
    is identical to the run-start one and must NOT be re-emitted."""
    parent = AgentDefinition(name="parent", handoffs=[handoff("child")])
    child = AgentDefinition(name="child", instructions="child")
    session = InMemorySession("handoff-s3")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_child", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(
        parent, "go", model_call_fn=model, session=session, agent_registry={"child": child}
    )
    enveloped = await session.get_enveloped()
    handoff_ctxs = [
        env
        for env in enveloped
        if isinstance(env.item, TurnContextItem) and env.envelope.source == "handoff"
    ]
    assert handoff_ctxs == []
    # The handoff-sourced AgentMetadataItem still landed though.
    handoff_metas = [
        env
        for env in enveloped
        if isinstance(env.item, AgentMetadataItem) and env.envelope.source == "handoff"
    ]
    assert len(handoff_metas) == 1


@pytest.mark.asyncio
async def test_handoff_agent_metadata_carries_new_agent_tools_and_handoffs():
    """The metadata snapshot must reflect the new agent, not the old."""

    @tool
    def child_only_tool() -> str:
        """child-only."""
        return "x"

    parent = AgentDefinition(name="parent", handoffs=[handoff("child")])
    child = AgentDefinition(name="child", instructions="child", tools=[child_only_tool])
    session = InMemorySession("handoff-s4")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_child", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(
        parent, "go", model_call_fn=model, session=session, agent_registry={"child": child}
    )
    enveloped = await session.get_enveloped()
    handoff_meta = next(
        env.item
        for env in enveloped
        if isinstance(env.item, AgentMetadataItem) and env.envelope.source == "handoff"
    )
    assert handoff_meta.tools == ["child_only_tool"]
    # Child has no handoffs.
    assert handoff_meta.handoffs == []
