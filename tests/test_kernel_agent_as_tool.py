"""Tests for the agent-as-tool composition primitive."""

from __future__ import annotations

import pytest

from brain.kernel.agent_as_tool import agent_as_tool
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.run_context import RunContext
from brain.kernel.run_result import RunResult


def _ctx() -> RunContext:
    return RunContext(agent_name="parent")


async def _fake_sub_runner_returning(text: str):
    async def _sub(agent, input, *, ctx):
        return RunResult(final_output=text, last_agent=agent.name)

    return _sub


@pytest.mark.asyncio
async def test_basic_invocation_returns_final_output():
    sub = await _fake_sub_runner_returning("the answer")
    research = AgentDefinition(name="research")
    tool = agent_as_tool(research, sub_runner=sub)
    assert tool.name == "ask_research"
    assert "research" in tool.description
    result = await tool.invoke(_ctx(), {"input": "what is X?"})
    assert result == "the answer"


@pytest.mark.asyncio
async def test_custom_tool_name_and_description():
    sub = await _fake_sub_runner_returning("x")
    tool = agent_as_tool(
        AgentDefinition(name="r"),
        sub_runner=sub,
        tool_name="ask_researcher",
        description="My description.",
    )
    assert tool.name == "ask_researcher"
    assert tool.description == "My description."


@pytest.mark.asyncio
async def test_output_extractor_overrides_default():
    sub = await _fake_sub_runner_returning("ignored")

    def extract(result: RunResult):
        return {"agent": result.last_agent, "wrapped": True}

    tool = agent_as_tool(
        AgentDefinition(name="r"),
        sub_runner=sub,
        output_extractor=extract,
    )
    result = await tool.invoke(_ctx(), {"input": "x"})
    assert result == {"agent": "r", "wrapped": True}


@pytest.mark.asyncio
async def test_async_output_extractor_awaited():
    sub = await _fake_sub_runner_returning("text")

    async def extract(result: RunResult):
        return f"async:{result.final_output}"

    tool = agent_as_tool(AgentDefinition(name="r"), sub_runner=sub, output_extractor=extract)
    assert await tool.invoke(_ctx(), {"input": "x"}) == "async:text"


@pytest.mark.asyncio
async def test_sub_runner_failure_default_extractor():
    async def failing_sub(agent, input, *, ctx):
        return RunResult(error="boom", last_agent=agent.name)

    tool = agent_as_tool(AgentDefinition(name="r"), sub_runner=failing_sub)
    result = await tool.invoke(_ctx(), {"input": "x"})
    assert isinstance(result, dict)
    assert result["error"] == "boom"
    assert result["agent"] == "r"


@pytest.mark.asyncio
async def test_sub_context_decoupled_from_parent_budget():
    captured: list[RunContext] = []

    async def capturing_sub(agent, input, *, ctx):
        captured.append(ctx)
        return RunResult(final_output="ok", last_agent=agent.name)

    parent = _ctx()
    parent.budget.tool_calls_used = 5
    tool = agent_as_tool(AgentDefinition(name="r"), sub_runner=capturing_sub)
    await tool.invoke(parent, {"input": "x"})
    sub_ctx = captured[0]
    # Sub context has its own budget.
    assert sub_ctx.budget.tool_calls_used == 0
    # Parent ids propagated as metadata.
    assert sub_ctx.metadata.get("parent_run_id") == parent.run_id
    assert sub_ctx.metadata.get("parent_trace_id") == parent.trace_id


@pytest.mark.asyncio
async def test_default_sub_runner_calls_runner():
    from brain.kernel.runner import ModelReply

    async def model_fn(ctx, agent, items):
        return ModelReply(content="from real runner")

    from brain.kernel.agent_as_tool import default_sub_runner

    sub = default_sub_runner(model_fn)
    research = AgentDefinition(name="research")
    tool = agent_as_tool(research, sub_runner=sub)
    result = await tool.invoke(_ctx(), {"input": "X"})
    assert result == "from real runner"
