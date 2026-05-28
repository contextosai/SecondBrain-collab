"""Integration tests: agent_as_tool emit → AgentGraphStore ledger.

These tests pin down the end-to-end plumbing that Wave 3B adds:

* a successful subagent spawn lands an OPEN edge then transitions to
  CLOSED with a ``final_output_preview`` snippet;
* a crashing subagent transitions to FAILED with an ``error`` snippet;
* a cancelled subagent transitions to CANCELLED;
* an outer call_id surfaced via :func:`set_outer_call_id` shows up on
  both the SubagentStartItem and the spawn edge;
* with no ``__agent_graph_store__`` slot on ctx, spawns still work
  (silent skip — Wave 2 behaviour preserved);
* :meth:`KernelBootstrap.create(agent_graph_db_path=...)` opens a
  :class:`SQLiteAgentGraphStore` and :meth:`attach_to_ctx` makes the
  agent_as_tool wrapper find it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from brain.kernel.agent_as_tool import (
    AGENT_GRAPH_STORE_KEY,
    agent_as_tool,
    set_outer_call_id,
)
from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.agent_graph_store import (
    InMemoryAgentGraphStore,
    SQLiteAgentGraphStore,
    SpawnEdgeStatus,
)
from brain.kernel.bootstrap import KernelBootstrap
from brain.kernel.run_context import RunContext
from brain.kernel.run_result import RunResult


def _parent_ctx(store) -> RunContext:
    ctx = RunContext(agent_name="parent")
    ctx.metadata[AGENT_GRAPH_STORE_KEY] = store
    return ctx


@pytest.mark.asyncio
async def test_spawn_writes_open_then_closed_edge():
    store = InMemoryAgentGraphStore()
    captured_sub_run_id: dict[str, str] = {}

    async def sub_runner(agent, input, *, ctx):
        captured_sub_run_id["id"] = ctx.run_id
        return RunResult(final_output="answer-text", last_agent=agent.name)

    tool = agent_as_tool(
        AgentDefinition(name="researcher"),
        sub_runner=sub_runner,
        tool_name="ask_researcher",
    )
    parent_ctx = _parent_ctx(store)
    await tool.invoke(parent_ctx, {"input": "what?"})

    edge = await store.get_spawn_edge(captured_sub_run_id["id"])
    assert edge is not None
    assert edge.parent_thread_id == parent_ctx.run_id
    assert edge.subagent_name == "researcher"
    assert edge.status == SpawnEdgeStatus.CLOSED
    assert edge.metadata.get("final_output_preview") == "answer-text"


@pytest.mark.asyncio
async def test_spawn_runtime_exception_marks_failed():
    store = InMemoryAgentGraphStore()
    captured: dict[str, str] = {}

    async def sub_runner(agent, input, *, ctx):
        captured["id"] = ctx.run_id
        raise RuntimeError("kaboom")

    tool = agent_as_tool(
        AgentDefinition(name="researcher"),
        sub_runner=sub_runner,
    )
    with pytest.raises(RuntimeError):
        await tool.invoke(_parent_ctx(store), {"input": "x"})

    edge = await store.get_spawn_edge(captured["id"])
    assert edge is not None
    assert edge.status == SpawnEdgeStatus.FAILED
    assert "kaboom" in edge.metadata.get("error", "")


@pytest.mark.asyncio
async def test_spawn_returning_error_in_runresult_marks_failed():
    store = InMemoryAgentGraphStore()
    captured: dict[str, str] = {}

    async def sub_runner(agent, input, *, ctx):
        captured["id"] = ctx.run_id
        return RunResult(error="invalid input", last_agent=agent.name)

    tool = agent_as_tool(AgentDefinition(name="r"), sub_runner=sub_runner)
    await tool.invoke(_parent_ctx(store), {"input": "x"})

    edge = await store.get_spawn_edge(captured["id"])
    assert edge is not None
    assert edge.status == SpawnEdgeStatus.FAILED
    assert "invalid input" in edge.metadata.get("error", "")


@pytest.mark.asyncio
async def test_spawn_cancellation_marks_cancelled():
    store = InMemoryAgentGraphStore()
    captured: dict[str, str] = {}

    async def sub_runner(agent, input, *, ctx):
        captured["id"] = ctx.run_id
        raise asyncio.CancelledError()

    tool = agent_as_tool(AgentDefinition(name="r"), sub_runner=sub_runner)
    with pytest.raises(asyncio.CancelledError):
        await tool.invoke(_parent_ctx(store), {"input": "x"})

    edge = await store.get_spawn_edge(captured["id"])
    assert edge is not None
    assert edge.status == SpawnEdgeStatus.CANCELLED


@pytest.mark.asyncio
async def test_no_store_on_ctx_spawn_still_works():
    # No store attached on ctx -> silent skip; the sub-run must succeed
    # exactly like the pre-3B behaviour.
    async def sub_runner(agent, input, *, ctx):
        return RunResult(final_output="ok", last_agent=agent.name)

    tool = agent_as_tool(AgentDefinition(name="r"), sub_runner=sub_runner)
    result = await tool.invoke(RunContext(agent_name="parent"), {"input": "x"})
    assert result == "ok"


@pytest.mark.asyncio
async def test_outer_call_id_propagates_to_edge_via_contextvar():
    store = InMemoryAgentGraphStore()
    captured: dict[str, str] = {}

    async def sub_runner(agent, input, *, ctx):
        captured["id"] = ctx.run_id
        return RunResult(final_output="x", last_agent=agent.name)

    tool = agent_as_tool(AgentDefinition(name="r"), sub_runner=sub_runner)
    token = set_outer_call_id("call_outer_abc")
    try:
        await tool.invoke(_parent_ctx(store), {"input": "y"})
    finally:
        # Reset so other tests don't see this leak via the
        # process-global ContextVar default.
        import contextvars

        from brain.kernel.agent_as_tool import _outer_call_id_var

        _outer_call_id_var.reset(token) if isinstance(token, contextvars.Token) else None

    edge = await store.get_spawn_edge(captured["id"])
    assert edge is not None
    assert edge.parent_call_id == "call_outer_abc"


@pytest.mark.asyncio
async def test_sub_run_inherits_store_for_nested_spawns():
    # When agent A spawns B, B's ctx should carry the same ledger so a
    # further B->C spawn lands as a B-rooted edge in the same store.
    store = InMemoryAgentGraphStore()

    async def grandchild_runner(agent, input, *, ctx):
        return RunResult(final_output="gc-done", last_agent=agent.name)

    grandchild_tool = agent_as_tool(
        AgentDefinition(name="grandchild"),
        sub_runner=grandchild_runner,
        tool_name="ask_gc",
    )

    child_sub_run_id: dict[str, str] = {}

    async def child_runner(agent, input, *, ctx):
        child_sub_run_id["id"] = ctx.run_id
        # The store must be reachable through ctx.metadata so the
        # grandchild edge is also persisted.
        assert ctx.metadata.get(AGENT_GRAPH_STORE_KEY) is store
        # Spawn the grandchild from within the child's own context.
        await grandchild_tool.invoke(ctx, {"input": "nested"})
        return RunResult(final_output="child-done", last_agent=agent.name)

    child_tool = agent_as_tool(
        AgentDefinition(name="child"),
        sub_runner=child_runner,
        tool_name="ask_child",
    )
    parent_ctx = _parent_ctx(store)
    await child_tool.invoke(parent_ctx, {"input": "hi"})

    # Parent → child edge
    children = await store.list_children(parent_ctx.run_id)
    assert len(children) == 1
    assert children[0].subagent_name == "child"
    assert children[0].child_thread_id == child_sub_run_id["id"]
    # Child → grandchild edge
    grandchildren = await store.list_children(child_sub_run_id["id"])
    assert len(grandchildren) == 1
    assert grandchildren[0].subagent_name == "grandchild"
    # And BFS from root sees both.
    descendants = await store.list_descendants(parent_ctx.run_id)
    assert {e.subagent_name for e in descendants} == {"child", "grandchild"}


@pytest.mark.asyncio
async def test_bootstrap_with_agent_graph_db_path_creates_sqlite_store(tmp_path: Path):
    db = tmp_path / "graph.db"
    boot = KernelBootstrap.create(
        db_path=tmp_path / "kernel.db",
        with_antahkarana=False,
        with_karma=False,
        agent_graph_db_path=db,
    )
    try:
        assert boot.has_graph_store
        assert isinstance(boot.graph_store, SQLiteAgentGraphStore)

        # attach_to_ctx writes the slot — exercise it end-to-end.
        ctx = RunContext(agent_name="parent")
        boot.attach_to_ctx(ctx)
        assert ctx.metadata.get(AGENT_GRAPH_STORE_KEY) is boot.graph_store

        captured: dict[str, str] = {}

        async def sub_runner(agent, input, *, ctx):
            captured["id"] = ctx.run_id
            return RunResult(final_output="done", last_agent=agent.name)

        tool = agent_as_tool(AgentDefinition(name="r"), sub_runner=sub_runner)
        await tool.invoke(ctx, {"input": "x"})

        edge = await boot.graph_store.get_spawn_edge(captured["id"])
        assert edge is not None
        assert edge.status == SpawnEdgeStatus.CLOSED
    finally:
        if boot.graph_store is not None:
            await boot.graph_store.close()


@pytest.mark.asyncio
async def test_bootstrap_without_graph_store_attach_is_noop():
    boot = KernelBootstrap.create(
        db_path=":memory:",
        with_antahkarana=False,
        with_karma=False,
    )
    assert not boot.has_graph_store
    ctx = RunContext(agent_name="parent")
    boot.attach_to_ctx(ctx)
    assert AGENT_GRAPH_STORE_KEY not in ctx.metadata
