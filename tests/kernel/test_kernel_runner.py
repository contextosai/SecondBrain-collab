"""Tests for the reference Runner."""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.approvals import ApprovalDecision, ApprovalRegistry, AlwaysApproval
from brain.kernel.guardrails import (
    GuardrailResult,
    input_guardrail,
    output_guardrail,
)
from brain.kernel.handoff import HandoffInputData, handoff
from brain.kernel.items import (
    HandoffItem,
    MessageItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)
from brain.kernel.lifecycle import RunHooks
from brain.kernel.run_context import RunContext
from brain.kernel.run_error_handlers import RunErrorHandlerResult, RunErrorHandlers
from brain.kernel.runner import (
    ModelReply,
    ModelToolCall,
    Runner,
    RunnerConfig,
)
from brain.kernel.session import InMemorySession
from brain.kernel.stream_events import (
    AgentSwitchedEvent,
    RawDeltaEvent,
    RunCompletedEvent,
    ToolEndedEvent,
    ToolStartedEvent,
)
from brain.kernel.tool import tool
from brain.kernel.usage import Usage


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


def _model_returns(*replies: ModelReply):
    """Build a model_call_fn that yields *replies* across successive turns."""
    seq = list(replies)
    idx = {"n": 0}

    async def fn(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    return fn


# ---------------------------------------------------------------------------
# Single-turn happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_single_turn_text_reply():
    agent = AgentDefinition(name="echo", instructions="echo")
    model = _model_returns(
        ModelReply(content="hello", usage=Usage.from_call(input_tokens=5, output_tokens=3))
    )
    result = await Runner.run(agent, "hi", model_call_fn=model)
    assert result.final_output == "hello"
    assert result.last_agent == "echo"
    assert result.usage.total_tokens == 8
    assert any(isinstance(it, UserMessageItem) for it in result.items)
    assert any(isinstance(it, MessageItem) and it.content == "hello" for it in result.items)


@pytest.mark.asyncio
async def test_runner_writes_to_session():
    agent = AgentDefinition(name="a")
    model = _model_returns(ModelReply(content="reply"))
    session = InMemorySession("s1")
    await Runner.run(agent, "user prompt", model_call_fn=model, session=session)
    items = await session.get_items()
    assert any(it["role"] == "user" and it["content"] == "user prompt" for it in items)
    assert any(it["role"] == "assistant" and it["content"] == "reply" for it in items)


# ---------------------------------------------------------------------------
# Tool calls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_executes_tool_call_and_continues():
    @tool
    def add(a: int, b: int) -> int:
        """Add."""
        return a + b

    agent = AgentDefinition(name="math", tools=[add])
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="add", arguments={"a": 2, "b": 3}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="5"),
    )
    result = await Runner.run(agent, "what is 2+3", model_call_fn=model)
    assert result.final_output == "5"
    call_items = [it for it in result.items if isinstance(it, ToolCallItem)]
    out_items = [it for it in result.items if isinstance(it, ToolOutputItem)]
    assert len(call_items) == 1
    assert out_items[0].output == 5
    assert result.tool_use.call_count("add") == 1


@pytest.mark.asyncio
async def test_runner_handles_unknown_tool_with_error_item():
    agent = AgentDefinition(name="a")
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="ghost", arguments={})],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    result = await Runner.run(agent, "x", model_call_fn=model)
    out_items = [it for it in result.items if isinstance(it, ToolOutputItem)]
    assert out_items[0].success is False
    assert "unknown tool" in out_items[0].error


# ---------------------------------------------------------------------------
# Guardrails
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_trips_input_guardrail():
    @input_guardrail
    def deny(ctx, agent, payload):
        return GuardrailResult(tripwire_triggered="SECRET" in (payload or ""))

    agent = AgentDefinition(name="a", input_guardrails=[deny])
    model = _model_returns(ModelReply(content="never gets here"))
    result = await Runner.run(agent, "SECRET TOKEN", model_call_fn=model)
    assert result.error and "input_guardrail_tripped" in result.error
    assert "deny" in result.tripped_guardrails


@pytest.mark.asyncio
async def test_runner_trips_output_guardrail():
    @output_guardrail
    def deny(ctx, agent, out):
        return GuardrailResult(tripwire_triggered=out == "BAD")

    agent = AgentDefinition(name="a", output_guardrails=[deny])
    model = _model_returns(ModelReply(content="BAD"))
    result = await Runner.run(agent, "x", model_call_fn=model)
    assert result.error and "output_guardrail_tripped" in result.error


# ---------------------------------------------------------------------------
# Handoffs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_executes_handoff_to_registered_agent():
    refunds = AgentDefinition(name="refunds")
    triage = AgentDefinition(
        name="triage",
        handoffs=[handoff(agent_name="refunds")],
    )
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_refunds", arguments={})],
            finish_reason="tool_calls",
        ),
        ModelReply(content="refund processed"),
    )
    result = await Runner.run(
        triage,
        "I want a refund",
        model_call_fn=model,
        agent_registry={"refunds": refunds},
    )
    assert result.last_agent == "refunds"
    assert any(isinstance(it, HandoffItem) for it in result.items)
    assert result.final_output == "refund processed"


@pytest.mark.asyncio
async def test_runner_records_error_when_handoff_target_missing():
    triage = AgentDefinition(name="triage", handoffs=[handoff(agent_name="missing")])
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_missing", arguments={})],
            finish_reason="tool_calls",
        ),
        ModelReply(content="recovered"),
    )
    result = await Runner.run(triage, "x", model_call_fn=model)
    out_items = [it for it in result.items if isinstance(it, ToolOutputItem)]
    assert out_items[0].success is False
    assert "unknown agent" in out_items[0].error


@pytest.mark.asyncio
async def test_handoff_input_filter_runs_on_transcript():
    captured: list[HandoffInputData] = []

    def trim(data):
        captured.append(data)
        return data.clone(history=())

    target = AgentDefinition(name="b")
    triage = AgentDefinition(name="a", handoffs=[handoff(agent_name="b", input_filter=trim)])
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="transfer_to_b", arguments={})],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    result = await Runner.run(triage, "x", model_call_fn=model, agent_registry={"b": target})
    assert captured, "input filter should fire"
    assert result.last_agent == "b"


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_pauses_for_approval_and_resumes_on_approve():
    @tool(needs_approval=True)
    def dangerous(cmd: str) -> str:
        return f"ran:{cmd}"

    agent = AgentDefinition(name="a", tools=[dangerous])
    approvals = ApprovalRegistry(policy=AlwaysApproval())
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="dangerous", arguments={"cmd": "ls"}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    config = RunnerConfig(approvals=approvals)

    async def post_approval():
        # Wait for the runner to register the request, then approve.
        for _ in range(40):
            if approvals.get("c1") is not None:
                approvals.resolve("c1", ApprovalDecision.APPROVE)
                return
            await asyncio.sleep(0.01)

    asyncio.create_task(post_approval())
    result = await Runner.run(agent, "go", model_call_fn=model, config=config)
    out_items = [it for it in result.items if isinstance(it, ToolOutputItem)]
    assert out_items[0].success is True
    assert out_items[0].output == "ran:ls"


@pytest.mark.asyncio
async def test_runner_records_failure_on_approval_reject():
    @tool(needs_approval=True)
    def dangerous() -> str:
        return "ran"

    agent = AgentDefinition(name="a", tools=[dangerous])
    approvals = ApprovalRegistry(policy=AlwaysApproval())
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="dangerous", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )

    async def reject():
        for _ in range(40):
            if approvals.get("c1") is not None:
                approvals.resolve("c1", ApprovalDecision.REJECT, note="no thanks")
                return
            await asyncio.sleep(0.01)

    asyncio.create_task(reject())
    result = await Runner.run(
        agent, "go", model_call_fn=model, config=RunnerConfig(approvals=approvals)
    )
    out_items = [it for it in result.items if isinstance(it, ToolOutputItem)]
    assert out_items[0].success is False
    assert "no thanks" in out_items[0].error


# ---------------------------------------------------------------------------
# Lifecycle hooks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lifecycle_hooks_fire_in_order():
    events: list[str] = []

    class _Hooks(RunHooks):
        async def on_run_start(self, ctx, agent_name, input):
            events.append(f"run_start:{agent_name}")

        async def on_run_end(self, ctx, agent_name, output):
            events.append(f"run_end:{agent_name}:{output}")

        async def on_llm_start(self, ctx, agent_name, system_prompt, input_items):
            events.append("llm_start")

        async def on_llm_end(self, ctx, agent_name, response):
            events.append("llm_end")

    agent = AgentDefinition(name="a")
    model = _model_returns(ModelReply(content="hello"))
    await Runner.run(agent, "hi", model_call_fn=model, config=RunnerConfig(hooks=_Hooks()))
    assert events == [
        "run_start:a",
        "llm_start",
        "llm_end",
        "run_end:a:hello",
    ]


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_streamed_emits_events_and_finalises():
    agent = AgentDefinition(name="a")
    model = _model_returns(ModelReply(content="hello"))
    streamed = Runner.run_streamed(agent, "hi", model_call_fn=model)
    events = []
    async for ev in streamed.stream_events():
        events.append(ev)
    assert any(isinstance(e, AgentSwitchedEvent) for e in events)
    assert any(isinstance(e, RawDeltaEvent) for e in events)
    assert any(isinstance(e, RunCompletedEvent) for e in events)
    final = await streamed.finalize()
    assert final.final_output == "hello"


@pytest.mark.asyncio
async def test_run_streamed_emits_tool_events():
    @tool
    def t() -> str:
        return "result"

    agent = AgentDefinition(name="a", tools=[t])
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="t", arguments={}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    streamed = Runner.run_streamed(agent, "go", model_call_fn=model)
    events = []
    async for ev in streamed.stream_events():
        events.append(ev)
    assert any(isinstance(e, ToolStartedEvent) for e in events)
    assert any(isinstance(e, ToolEndedEvent) for e in events)


# ---------------------------------------------------------------------------
# Max-turns + error handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_invokes_max_turns_handler():
    # Model keeps calling the same fake tool forever.
    @tool
    def loop() -> str:
        return "again"

    agent = AgentDefinition(name="a", tools=[loop])
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="loop", arguments={})],
            finish_reason="tool_calls",
        )
    )
    handlers = RunErrorHandlers(
        max_turns=lambda input: RunErrorHandlerResult(
            final_output="gave up", include_in_history=True
        )
    )
    result = await Runner.run(
        agent, "x", model_call_fn=model, config=RunnerConfig(max_turns=2, error_handlers=handlers)
    )
    assert result.final_output == "gave up"


@pytest.mark.asyncio
async def test_runner_returns_error_when_max_turns_with_no_handler():
    @tool
    def loop() -> str:
        return "again"

    agent = AgentDefinition(name="a", tools=[loop])
    model = _model_returns(
        ModelReply(
            tool_calls=[ModelToolCall(name="loop", arguments={})],
            finish_reason="tool_calls",
        )
    )
    result = await Runner.run(agent, "x", model_call_fn=model, config=RunnerConfig(max_turns=2))
    assert result.error == "max_turns_exceeded"


@pytest.mark.asyncio
async def test_runner_handles_refusal_with_error_handler():
    agent = AgentDefinition(name="a")
    model = _model_returns(ModelReply(refusal="cannot comply"))
    handlers = RunErrorHandlers(
        model_refusal=lambda input: RunErrorHandlerResult(final_output="apologies")
    )
    result = await Runner.run(
        agent, "x", model_call_fn=model, config=RunnerConfig(error_handlers=handlers)
    )
    assert result.final_output == "apologies"
