"""Tests for the Anthropic provider adapter.

Uses a fake :class:`LLMProvider` subclass so the suite is hermetic — no
network, no API key needed.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.anthropic_adapter import (
    function_tools_to_provider_schema,
    items_to_provider_messages,
    make_model_call_fn,
    make_streaming_model_call_fn,
    provider_result_to_model_reply,
)
from brain.kernel.items import (
    GuardrailItem,
    HandoffItem,
    MessageItem,
    ReasoningItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)
from brain.kernel.run_context import RunContext
from brain.kernel.runner import Runner
from brain.kernel.tool import tool


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class _FakeToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class _FakeProviderResult:
    text: str = ""
    tool_calls: list[_FakeToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    partial: bool = False


@dataclass
class _FakeStreamEvent:
    type: str
    text: str = ""
    tool_call: _FakeToolCall | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    partial: bool = False


class _FakeProvider:
    """Records calls and returns scripted :class:`_FakeProviderResult`s."""

    def __init__(self, results: list[_FakeProviderResult]) -> None:
        self.results = list(results)
        self.last_messages: list[dict[str, Any]] | None = None
        self.last_tools: list[dict[str, Any]] | None = None
        self.last_kwargs: dict[str, Any] = {}
        self.call_count = 0

    def generate(self, *, messages, tools, tool_choice="auto", **kwargs):
        self.last_messages = messages
        self.last_tools = tools
        self.last_kwargs = {"tool_choice": tool_choice, **kwargs}
        idx = self.call_count
        self.call_count += 1
        return self.results[min(idx, len(self.results) - 1)]

    def generate_stream(self, *, messages, tools, tool_choice="auto", **kwargs):
        # Convert the next result into a synthetic stream.
        self.last_messages = messages
        self.last_tools = tools
        self.last_kwargs = {"tool_choice": tool_choice, **kwargs}
        idx = self.call_count
        self.call_count += 1
        result = self.results[min(idx, len(self.results) - 1)]
        if result.text:
            # Split into a couple of chunks to mimic streaming.
            mid = max(1, len(result.text) // 2)
            yield _FakeStreamEvent(type="text_delta", text=result.text[:mid])
            yield _FakeStreamEvent(type="text_delta", text=result.text[mid:])
        for tc in result.tool_calls:
            yield _FakeStreamEvent(type="tool_call_start", tool_call=tc)
        yield _FakeStreamEvent(
            type="done",
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cache_read_tokens=result.cache_read_tokens,
            partial=result.partial,
        )


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


# ---------------------------------------------------------------------------
# items_to_provider_messages
# ---------------------------------------------------------------------------


def test_items_to_provider_messages_basic():
    items = [
        UserMessageItem(agent_name="user", content="hi"),
        MessageItem(agent_name="a", content="hello"),
    ]
    out = items_to_provider_messages(items)
    assert out == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]


def test_items_to_provider_messages_prepends_system_prompt_with_cache_stable():
    items = [UserMessageItem(agent_name="user", content="hi")]
    out = items_to_provider_messages(items, system_prompt="you are helpful")
    assert out[0] == {
        "role": "system",
        "content": "you are helpful",
        "cache_stable": True,
    }
    assert out[1]["role"] == "user"


def test_items_to_provider_messages_system_cache_stable_can_be_disabled():
    out = items_to_provider_messages(
        [UserMessageItem(agent_name="user", content="x")],
        system_prompt="dynamic",
        system_cache_stable=False,
    )
    assert out[0]["cache_stable"] is False


def test_items_to_provider_messages_groups_tool_calls_into_one_assistant_message():
    items = [
        ToolCallItem(agent_name="a", tool_name="t1", arguments={"x": 1}, call_id="c1"),
        ToolCallItem(agent_name="a", tool_name="t2", arguments={"y": 2}, call_id="c2"),
        ToolOutputItem(agent_name="a", tool_name="t1", output="r1", call_id="c1"),
    ]
    out = items_to_provider_messages(items)
    assert out[0]["role"] == "assistant_tool_calls"
    assert len(out[0]["tool_calls"]) == 2
    assert {tc["name"] for tc in out[0]["tool_calls"]} == {"t1", "t2"}
    assert out[1]["role"] == "tool"
    assert out[1]["tool_call_id"] == "c1"
    assert out[1]["content"] == "r1"


def test_items_to_provider_messages_serialises_non_string_tool_output_as_json():
    items = [
        ToolOutputItem(agent_name="a", tool_name="t", output={"hits": 3}, call_id="c1"),
    ]
    out = items_to_provider_messages(items)
    assert "hits" in out[0]["content"]


def test_items_to_provider_messages_failed_tool_uses_error_string():
    items = [
        ToolOutputItem(agent_name="a", tool_name="t", success=False, error="boom", call_id="c1"),
    ]
    out = items_to_provider_messages(items)
    assert out[0]["content"] == "boom"


def test_items_to_provider_messages_skips_handoff_reasoning_guardrail():
    items = [
        UserMessageItem(agent_name="u", content="hi"),
        HandoffItem(agent_name="framework", from_agent="a", to_agent="b"),
        ReasoningItem(agent_name="a", content="thinking..."),
        GuardrailItem(agent_name="g", guardrail_name="g", stage="input", tripped=False),
    ]
    out = items_to_provider_messages(items)
    assert len(out) == 1
    assert out[0]["role"] == "user"


def test_items_to_provider_messages_keeps_existing_system_items():
    items = [
        MessageItem(agent_name="a", content="static sys", role="system"),
        UserMessageItem(agent_name="u", content="hi"),
    ]
    out = items_to_provider_messages(items)
    assert out[0]["role"] == "system"
    assert out[0]["content"] == "static sys"
    assert "cache_stable" not in out[0]  # only the prompt-injected one carries it


# ---------------------------------------------------------------------------
# function_tools_to_provider_schema
# ---------------------------------------------------------------------------


def test_function_tools_to_provider_schema_produces_function_entries():
    @tool
    def add(a: int, b: int) -> int:
        """Add."""
        return a + b

    schemas = function_tools_to_provider_schema([add])
    assert len(schemas) == 1
    entry = schemas[0]
    assert entry["type"] == "function"
    assert entry["name"] == "add"
    assert "description" in entry
    assert "properties" in entry["parameters"]


def test_function_tools_empty_list_returns_empty():
    assert function_tools_to_provider_schema([]) == []


# ---------------------------------------------------------------------------
# provider_result_to_model_reply
# ---------------------------------------------------------------------------


def test_provider_result_text_only_reply():
    result = _FakeProviderResult(text="hello", input_tokens=10, output_tokens=5)
    reply = provider_result_to_model_reply(result)
    assert reply.content == "hello"
    assert reply.finish_reason == "stop"
    assert reply.usage.input_tokens == 10
    assert reply.usage.output_tokens == 5
    assert reply.tool_calls == []


def test_provider_result_with_tool_calls():
    result = _FakeProviderResult(
        text="calling",
        tool_calls=[_FakeToolCall(id="c1", name="search", arguments={"q": "x"})],
    )
    reply = provider_result_to_model_reply(result)
    assert reply.finish_reason == "tool_calls"
    assert len(reply.tool_calls) == 1
    assert reply.tool_calls[0].name == "search"
    assert reply.tool_calls[0].arguments == {"q": "x"}
    assert reply.tool_calls[0].call_id == "c1"


def test_provider_result_cache_read_tokens_threaded_to_usage():
    result = _FakeProviderResult(
        text="x", input_tokens=1000, output_tokens=5, cache_read_tokens=800
    )
    reply = provider_result_to_model_reply(result)
    assert reply.usage.cached_input_tokens == 800


def test_provider_result_partial_maps_to_length_finish():
    result = _FakeProviderResult(text="trunc", partial=True)
    reply = provider_result_to_model_reply(result)
    assert reply.finish_reason == "length"


# ---------------------------------------------------------------------------
# make_model_call_fn (non-streaming end-to-end through Runner)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_make_model_call_fn_passes_messages_and_tools():
    provider = _FakeProvider([_FakeProviderResult(text="hi")])
    fn = make_model_call_fn(provider, tool_choice="auto", timeout_s=42)
    agent = AgentDefinition(name="a", instructions="be helpful")

    reply = await fn(_ctx(), agent, [UserMessageItem(agent_name="u", content="hello")])

    assert reply.content == "hi"
    # System prompt was prepended.
    assert provider.last_messages[0]["role"] == "system"
    assert provider.last_messages[0]["content"] == "be helpful"
    assert provider.last_messages[1]["role"] == "user"
    # Tool list empty when agent has no tools.
    assert provider.last_tools == []
    # Kwargs threaded through.
    assert provider.last_kwargs["tool_choice"] == "auto"
    assert provider.last_kwargs["timeout_s"] == 42


@pytest.mark.asyncio
async def test_make_model_call_fn_threads_thinking_budget_from_ctx():
    provider = _FakeProvider([_FakeProviderResult(text="x")])
    fn = make_model_call_fn(provider)
    ctx = _ctx()
    ctx.budget.thinking_budget_tokens = 4096
    await fn(ctx, AgentDefinition(name="a"), [])
    assert provider.last_kwargs["thinking_budget_tokens"] == 4096


@pytest.mark.asyncio
async def test_make_model_call_fn_explicit_thinking_budget_wins():
    provider = _FakeProvider([_FakeProviderResult(text="x")])
    fn = make_model_call_fn(provider, thinking_budget_tokens=2048)
    ctx = _ctx()
    ctx.budget.thinking_budget_tokens = 8192
    await fn(ctx, AgentDefinition(name="a"), [])
    assert provider.last_kwargs["thinking_budget_tokens"] == 2048


@pytest.mark.asyncio
async def test_runner_end_to_end_text_reply():
    provider = _FakeProvider([_FakeProviderResult(text="hello world", input_tokens=10)])
    fn = make_model_call_fn(provider)
    agent = AgentDefinition(name="echo", instructions="echo back")
    result = await Runner.run(agent, "ping", model_call_fn=fn)
    assert result.final_output == "hello world"
    assert result.usage.input_tokens == 10


@pytest.mark.asyncio
async def test_runner_end_to_end_with_tool_call():
    @tool
    def add(a: int, b: int) -> int:
        """Add."""
        return a + b

    provider = _FakeProvider(
        [
            _FakeProviderResult(
                tool_calls=[_FakeToolCall(id="c1", name="add", arguments={"a": 2, "b": 3})],
            ),
            _FakeProviderResult(text="5"),
        ]
    )
    fn = make_model_call_fn(provider)
    agent = AgentDefinition(name="math", tools=[add])
    result = await Runner.run(agent, "2 plus 3", model_call_fn=fn)
    assert result.final_output == "5"
    assert provider.call_count == 2
    # Tool schema reached the provider.
    assert provider.last_tools and provider.last_tools[0]["name"] == "add"


# ---------------------------------------------------------------------------
# make_streaming_model_call_fn
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_streaming_model_call_fn_forwards_deltas():
    provider = _FakeProvider([_FakeProviderResult(text="hello world", input_tokens=12)])
    chunks: list[str] = []

    def on_delta(s: str) -> None:
        chunks.append(s)

    fn = make_streaming_model_call_fn(provider, on_delta=on_delta)
    reply = await fn(_ctx(), AgentDefinition(name="a"), [])

    assert "".join(chunks) == "hello world"
    assert reply.content == "hello world"
    assert reply.finish_reason == "stop"
    assert reply.usage.input_tokens == 12


@pytest.mark.asyncio
async def test_streaming_model_call_fn_aggregates_tool_calls():
    provider = _FakeProvider(
        [
            _FakeProviderResult(
                text="calling",
                tool_calls=[
                    _FakeToolCall(id="c1", name="search", arguments={"q": "x"}),
                ],
            )
        ]
    )
    fn = make_streaming_model_call_fn(provider)
    reply = await fn(_ctx(), AgentDefinition(name="a"), [])
    assert reply.finish_reason == "tool_calls"
    assert len(reply.tool_calls) == 1
    assert reply.tool_calls[0].name == "search"


@pytest.mark.asyncio
async def test_streaming_on_delta_async_callback_awaited():
    provider = _FakeProvider([_FakeProviderResult(text="abcdef")])
    captured: list[str] = []

    async def on_delta(s: str) -> None:
        await asyncio.sleep(0)
        captured.append(s)

    fn = make_streaming_model_call_fn(provider, on_delta=on_delta)
    await fn(_ctx(), AgentDefinition(name="a"), [])
    assert "".join(captured) == "abcdef"


@pytest.mark.asyncio
async def test_streaming_partial_response_maps_to_length():
    provider = _FakeProvider([_FakeProviderResult(text="trunc", partial=True)])
    fn = make_streaming_model_call_fn(provider)
    reply = await fn(_ctx(), AgentDefinition(name="a"), [])
    assert reply.finish_reason == "length"


@pytest.mark.asyncio
async def test_streaming_empty_text_yields_stop_with_no_chunks():
    provider = _FakeProvider([_FakeProviderResult(text="", input_tokens=1)])
    chunks: list[str] = []
    fn = make_streaming_model_call_fn(provider, on_delta=chunks.append)
    reply = await fn(_ctx(), AgentDefinition(name="a"), [])
    assert chunks == []
    assert reply.content == ""
    assert reply.finish_reason == "stop"


@pytest.mark.asyncio
async def test_runner_streamed_with_streaming_adapter_emits_raw_deltas():
    from brain.kernel.stream_events import RawDeltaEvent

    provider = _FakeProvider([_FakeProviderResult(text="hi there")])

    # Capture deltas the adapter sees; the runner separately emits a
    # RawDeltaEvent for reply.content at the end of the turn.
    seen_deltas: list[str] = []
    fn = make_streaming_model_call_fn(provider, on_delta=seen_deltas.append)

    agent = AgentDefinition(name="echo")
    streamed = Runner.run_streamed(agent, "go", model_call_fn=fn)
    events = []
    async for ev in streamed.stream_events():
        events.append(ev)
    final = await streamed.finalize()

    assert "".join(seen_deltas) == "hi there"
    assert final.final_output == "hi there"
    # Runner also emits its own RawDeltaEvent for the full reply text.
    assert any(isinstance(e, RawDeltaEvent) and e.data == "hi there" for e in events)
