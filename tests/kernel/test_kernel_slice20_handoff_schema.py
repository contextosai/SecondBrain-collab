"""Slice 20 handoff schema and successful handoff regressions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.anthropic_adapter import _handoff_tools_schema, make_model_call_fn
from brain.kernel.handoff import handoff
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelReply, ModelToolCall, Runner
from brain.kernel.tool import tool


@dataclass
class _FakeProviderResult:
    text: str = "ok"
    tool_calls: list[Any] = field(default_factory=list)
    input_tokens: int = 1
    output_tokens: int = 1
    cache_read_tokens: int = 0
    partial: bool = False


class _RecordingProvider:
    """Captures the tools schema sent to ``generate`` for assertions."""

    def __init__(self) -> None:
        self.last_tools: list[dict[str, Any]] | None = None

    def generate(self, *, messages, tools, **kwargs):
        self.last_tools = list(tools or [])
        return _FakeProviderResult(text="ok")


@pytest.mark.asyncio
async def test_handoff_tools_schema_includes_each_handoff():
    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", description="Hand to refunds")],
    )
    ctx = RunContext(agent_name="triage")
    schema = await _handoff_tools_schema(source, ctx)
    assert len(schema) == 1
    entry = schema[0]
    assert entry["type"] == "function"
    assert entry["name"] == "transfer_to_refunds"
    assert "refunds" in entry["description"]
    assert "parameters" in entry
    _ = target  # silence linter


@pytest.mark.asyncio
async def test_handoff_tools_schema_skips_disabled_handoffs():
    source = AgentDefinition(
        name="triage",
        handoffs=[
            handoff(agent_name="refunds", is_enabled=False),
            handoff(agent_name="billing", is_enabled=True),
        ],
    )
    schema = await _handoff_tools_schema(source, RunContext(agent_name="triage"))
    names = [e["name"] for e in schema]
    assert "transfer_to_refunds" not in names
    assert "transfer_to_billing" in names


@pytest.mark.asyncio
async def test_adapter_sends_handoff_tools_to_provider():
    """The full make_model_call_fn round-trip sends transfer_to_* in tools."""

    provider = _RecordingProvider()
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds"), handoff(agent_name="billing")],
    )
    fn = make_model_call_fn(provider)
    await Runner.run(source, "I need help", model_call_fn=fn)
    assert provider.last_tools is not None
    names = {t["name"] for t in provider.last_tools}
    assert "transfer_to_refunds" in names
    assert "transfer_to_billing" in names


@pytest.mark.asyncio
async def test_adapter_combines_function_tools_and_handoffs():
    @tool
    def vault_search(q: str) -> str:
        return f"hit:{q}"

    provider = _RecordingProvider()
    source = AgentDefinition(
        name="triage",
        tools=[vault_search],
        handoffs=[handoff(agent_name="refunds")],
    )
    fn = make_model_call_fn(provider)
    await Runner.run(source, "x", model_call_fn=fn)
    names = {t["name"] for t in provider.last_tools or []}
    assert "vault_search" in names
    assert "transfer_to_refunds" in names


@pytest.mark.asyncio
async def test_adapter_dynamic_handoff_predicate_skips_when_false():
    """is_enabled callable honoured per-turn."""

    def disabled(ctx, current_agent):
        return False

    provider = _RecordingProvider()
    source = AgentDefinition(name="triage", handoffs=[handoff(agent_name="r", is_enabled=disabled)])
    fn = make_model_call_fn(provider)
    await Runner.run(source, "x", model_call_fn=fn)
    names = {t["name"] for t in provider.last_tools or []}
    assert "transfer_to_r" not in names


@pytest.mark.asyncio
async def test_typed_handoff_payload_validated_before_swap():
    """Round-5 P2 repro: invalid empty payload must NOT swap agents.

    Before the fix the runner only stored ``handoff_taken`` and
    swapped agents unconditionally, bypassing pydantic validation
    and the user-supplied ``on_handoff`` callback.
    """
    from pydantic import BaseModel

    class _Reason(BaseModel):
        reason: str

    fired: list[Any] = []

    async def _on_handoff(ctx, payload):
        fired.append(payload)

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_type=_Reason, on_handoff=_on_handoff)],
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

    res = await Runner.run(
        source,
        "refund pls",
        model_call_fn=model,
        agent_registry={"refunds": target},
    )
    # Agent stays on triage because payload was missing.
    assert res.last_agent == "triage"
    assert fired == []


@pytest.mark.asyncio
async def test_typed_handoff_happy_path_fires_callback():
    from pydantic import BaseModel

    class _Reason(BaseModel):
        reason: str

    fired: list[str] = []

    async def _on_handoff(ctx, payload):
        fired.append(payload.reason)

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", input_type=_Reason, on_handoff=_on_handoff)],
    )

    state = {"step": 0}

    async def model(ctx, agent, items):
        state["step"] += 1
        if state["step"] == 1:
            return ModelReply(
                tool_calls=[
                    ModelToolCall(
                        name="transfer_to_refunds",
                        arguments={"reason": "expired voucher"},
                        call_id="h1",
                    )
                ],
                finish_reason="tool_calls",
            )
        return ModelReply(content="done")

    res = await Runner.run(
        source,
        "refund pls",
        model_call_fn=model,
        agent_registry={"refunds": target},
    )
    assert res.last_agent == "refunds"
    assert fired == ["expired voucher"]


@pytest.mark.asyncio
async def test_zero_arg_handoff_callback_fires():
    """``handoff(on_handoff=fn)`` with no input_type still fires ``fn(ctx)``."""

    fired: list[bool] = []

    async def _on_handoff(ctx):
        fired.append(True)

    target = AgentDefinition(name="refunds")
    source = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds", on_handoff=_on_handoff)],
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

    res = await Runner.run(
        source,
        "go",
        model_call_fn=model,
        agent_registry={"refunds": target},
    )
    assert res.last_agent == "refunds"
    assert fired == [True]
