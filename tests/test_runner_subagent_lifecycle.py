"""agent_as_tool spawns emit SubagentStart/Stop into the parent session.

The wrapper deliberately keeps the parent and the child runs sandboxed
(separate budgets, separate sessions when the caller passes one), but
the *fact* that a delegation happened is part of the parent's audit
trail. These tests pin down:

* a successful sub-run emits a SubagentStartItem then a
  SubagentStopItem with the same ``subagent_session_id`` and
  ``success=True``;
* a crashing sub-run still emits SubagentStop with ``success=False``;
* the derived-state replay sees ``active_subagents`` drained to empty
  after Stop and ``subagent_run_count`` incremented.
"""

from __future__ import annotations

import pytest

from brain.kernel.agent_as_tool import agent_as_tool
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.item_applier import default_metadata_appliers
from brain.kernel.items import SubagentStartItem, SubagentStopItem
from brain.kernel.run_result import RunResult
from brain.kernel.runner import ModelReply, ModelToolCall, Runner
from brain.kernel.session import InMemorySession


def _model_returns(*replies: ModelReply):
    seq = list(replies)
    idx = {"n": 0}

    async def fn(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    return fn


@pytest.mark.asyncio
async def test_subagent_spawn_emits_start_then_stop_with_success():
    sub_agent = AgentDefinition(name="researcher", instructions="research")

    async def sub_runner(agent, input, *, ctx):
        return RunResult(final_output="done", last_agent=agent.name)

    sub_tool = agent_as_tool(sub_agent, sub_runner=sub_runner, tool_name="ask_researcher")
    parent = AgentDefinition(name="orchestrator", tools=[sub_tool])
    session = InMemorySession("subagent-s1")
    model = _model_returns(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="ask_researcher", arguments={"input": "topic"}, call_id="c1")
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    await Runner.run(parent, "go", model_call_fn=model, session=session)

    enveloped = await session.get_enveloped()
    starts = [env for env in enveloped if isinstance(env.item, SubagentStartItem)]
    stops = [env for env in enveloped if isinstance(env.item, SubagentStopItem)]
    assert len(starts) == 1
    assert len(stops) == 1
    assert starts[0].item.subagent_name == "researcher"
    assert starts[0].item.subagent_session_id == stops[0].item.subagent_session_id
    assert stops[0].item.success is True
    assert stops[0].item.final_output == "done"
    assert starts[0].envelope.source == "runner"
    assert stops[0].envelope.source == "runner"


@pytest.mark.asyncio
async def test_subagent_runtime_failure_still_emits_stop_with_success_false():
    sub_agent = AgentDefinition(name="researcher", instructions="research")

    async def sub_runner(agent, input, *, ctx):
        raise RuntimeError("kaboom")

    sub_tool = agent_as_tool(sub_agent, sub_runner=sub_runner, tool_name="ask_researcher")
    parent = AgentDefinition(name="orchestrator", tools=[sub_tool])
    session = InMemorySession("subagent-s2")
    model = _model_returns(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="ask_researcher", arguments={"input": "topic"}, call_id="c1")
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(parent, "go", model_call_fn=model, session=session)

    enveloped = await session.get_enveloped()
    stops = [env for env in enveloped if isinstance(env.item, SubagentStopItem)]
    assert len(stops) == 1
    assert stops[0].item.success is False


@pytest.mark.asyncio
async def test_subagent_returns_error_in_runresult_marks_stop_unsuccessful():
    sub_agent = AgentDefinition(name="researcher", instructions="research")

    async def sub_runner(agent, input, *, ctx):
        return RunResult(error="invalid input", last_agent=agent.name)

    sub_tool = agent_as_tool(sub_agent, sub_runner=sub_runner, tool_name="ask_researcher")
    parent = AgentDefinition(name="orchestrator", tools=[sub_tool])
    session = InMemorySession("subagent-s3")
    model = _model_returns(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="ask_researcher", arguments={"input": "x"}, call_id="c1")
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(parent, "go", model_call_fn=model, session=session)

    enveloped = await session.get_enveloped()
    stops = [env for env in enveloped if isinstance(env.item, SubagentStopItem)]
    assert len(stops) == 1
    assert stops[0].item.success is False


@pytest.mark.asyncio
async def test_derived_state_tracks_subagent_count_and_drains_active():
    sub_agent = AgentDefinition(name="researcher", instructions="research")

    async def sub_runner(agent, input, *, ctx):
        return RunResult(final_output="data", last_agent=agent.name)

    sub_tool = agent_as_tool(sub_agent, sub_runner=sub_runner, tool_name="ask_researcher")
    parent = AgentDefinition(name="orchestrator", tools=[sub_tool])
    session = InMemorySession("subagent-s4")
    model = _model_returns(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="ask_researcher", arguments={"input": "a"}, call_id="c1"),
                ModelToolCall(name="ask_researcher", arguments={"input": "b"}, call_id="c2"),
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    await Runner.run(parent, "go", model_call_fn=model, session=session)

    state = await session.derived_state(default_metadata_appliers())
    assert state["subagent_run_count"] == 2
    # Both started and both stopped => active map drained.
    assert state["active_subagents"] == {}


@pytest.mark.asyncio
async def test_no_emission_when_parent_has_no_session():
    sub_agent = AgentDefinition(name="researcher", instructions="research")

    async def sub_runner(agent, input, *, ctx):
        return RunResult(final_output="x", last_agent=agent.name)

    sub_tool = agent_as_tool(sub_agent, sub_runner=sub_runner, tool_name="ask_researcher")
    parent = AgentDefinition(name="orchestrator", tools=[sub_tool])
    model = _model_returns(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="ask_researcher", arguments={"input": "topic"}, call_id="c1")
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="done"),
    )
    # No session: nothing to emit to. Must not raise.
    result = await Runner.run(parent, "go", model_call_fn=model)
    assert result.error is None


@pytest.mark.asyncio
async def test_subagent_start_carries_subagent_session_id_matching_sub_run_id():
    captured = {}

    sub_agent = AgentDefinition(name="researcher", instructions="research")

    async def sub_runner(agent, input, *, ctx):
        captured["sub_run_id"] = ctx.run_id
        return RunResult(final_output="d", last_agent=agent.name)

    sub_tool = agent_as_tool(sub_agent, sub_runner=sub_runner, tool_name="ask_researcher")
    parent = AgentDefinition(name="orchestrator", tools=[sub_tool])
    session = InMemorySession("subagent-s5")
    model = _model_returns(
        ModelReply(
            tool_calls=[
                ModelToolCall(name="ask_researcher", arguments={"input": "x"}, call_id="c1")
            ],
            finish_reason="tool_calls",
        ),
        ModelReply(content="ok"),
    )
    await Runner.run(parent, "go", model_call_fn=model, session=session)
    enveloped = await session.get_enveloped()
    start = next(env.item for env in enveloped if isinstance(env.item, SubagentStartItem))
    # The wrapper stamps the sub-run's run_id as subagent_session_id.
    assert start.subagent_session_id == captured["sub_run_id"]
