"""Tests for the ToolSpec → FunctionTool adapter."""

from __future__ import annotations

import pytest

from brain.kernel.contracts import (
    SafetyClass,
    ToolArgSchema,
    ToolSpec,
)
from brain.kernel.run_context import RunContext
from brain.kernel.tool import ToolExecutionError
from brain.kernel.tooling import ToolPolicy
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.registry import ToolRegistry
from brain.kernel.toolspec_adapter import (
    function_tools_from_registry,
    toolspec_to_function_tool,
    toolspec_to_json_schema,
)


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


def _make_spec(
    tool_id: str = "vault.search",
    safety: SafetyClass = SafetyClass.READ_ONLY,
    args: list[ToolArgSchema] | None = None,
) -> ToolSpec:
    return ToolSpec(
        tool_id=tool_id,
        name=tool_id.title(),
        description=f"Description for {tool_id}",
        safety_class=safety,
        args_schema=args
        or [
            ToolArgSchema(name="query", type="string", required=True, description="Query"),
            ToolArgSchema(name="limit", type="integer", required=False, default=10),
        ],
    )


def _build_registry_with(spec: ToolSpec, fn) -> tuple[ToolRegistry, ToolExecutor]:
    registry = ToolRegistry()
    registry.register(spec, fn)
    executor = ToolExecutor(registry, policy=ToolPolicy.normal())
    return registry, executor


# ---------------------------------------------------------------------------
# toolspec_to_json_schema
# ---------------------------------------------------------------------------


def test_json_schema_from_args():
    spec = _make_spec()
    schema = toolspec_to_json_schema(spec)
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"query", "limit"}
    assert schema["properties"]["query"]["type"] == "string"
    assert schema["properties"]["limit"]["type"] == "integer"
    assert "query" in schema["required"]


def test_json_schema_preserves_default():
    spec = _make_spec(args=[ToolArgSchema(name="x", type="integer", required=False, default=42)])
    schema = toolspec_to_json_schema(spec)
    assert schema["properties"]["x"]["default"] == 42


def test_json_schema_includes_description():
    spec = _make_spec(
        args=[ToolArgSchema(name="q", type="string", required=True, description="hi")]
    )
    schema = toolspec_to_json_schema(spec)
    assert schema["properties"]["q"]["description"] == "hi"


def test_json_schema_unknown_type_falls_back_to_string():
    spec = _make_spec(args=[ToolArgSchema(name="x", type="custom_thing", required=True)])
    schema = toolspec_to_json_schema(spec)
    assert schema["properties"]["x"]["type"] == "string"


# ---------------------------------------------------------------------------
# toolspec_to_function_tool
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wrapped_tool_invokes_executor_and_returns_data():
    spec = _make_spec()
    registry, executor = _build_registry_with(
        spec, lambda *, query, limit=10: {"hits": [query, limit]}
    )
    tool = toolspec_to_function_tool(spec, executor)
    assert tool.name == "vault.search"
    result = await tool.invoke(_ctx(), {"query": "x", "limit": 5})
    assert result == {"hits": ["x", 5]}


@pytest.mark.asyncio
async def test_wrapped_tool_raises_on_failure_with_error_code():
    spec = _make_spec()

    def boom(*, query, limit=10):
        raise RuntimeError("disk full")

    registry, executor = _build_registry_with(spec, boom)
    tool = toolspec_to_function_tool(spec, executor)
    with pytest.raises(ToolExecutionError, match="vault.search"):
        await tool.invoke(_ctx(), {"query": "x"})


def test_safety_class_destructive_defaults_to_needs_approval():
    spec = _make_spec(safety=SafetyClass.DESTRUCTIVE)
    registry, executor = _build_registry_with(spec, lambda *, query, limit=10: {})
    tool = toolspec_to_function_tool(spec, executor)
    assert tool.needs_approval is True


def test_safety_class_read_only_does_not_need_approval():
    spec = _make_spec(safety=SafetyClass.READ_ONLY)
    registry, executor = _build_registry_with(spec, lambda *, query, limit=10: {})
    tool = toolspec_to_function_tool(spec, executor)
    assert tool.needs_approval is False


def test_explicit_needs_approval_override():
    spec = _make_spec(safety=SafetyClass.READ_ONLY)
    registry, executor = _build_registry_with(spec, lambda *, query, limit=10: {})
    tool = toolspec_to_function_tool(spec, executor, needs_approval=True)
    assert tool.needs_approval is True


def test_metadata_includes_provenance():
    spec = _make_spec()
    registry, executor = _build_registry_with(spec, lambda *, query, limit=10: {})
    tool = toolspec_to_function_tool(spec, executor)
    assert tool.metadata["via"] == "toolspec_adapter"
    assert tool.metadata["tool_spec_id"] == "vault.search"
    assert tool.metadata["safety_class"] == "read_only"


@pytest.mark.asyncio
async def test_wrapped_tool_passes_run_context_through_to_executor():
    captured: list[RunContext] = []
    spec = _make_spec()

    def fn(*, query, limit=10, **_):
        return {"q": query}

    registry = ToolRegistry()
    registry.register(spec, fn)
    real_executor = ToolExecutor(registry, policy=ToolPolicy.normal())

    original_execute = real_executor.execute

    def wrapped_execute(ctx, tool_id, args, **kw):
        captured.append(ctx)
        return original_execute(ctx, tool_id, args, **kw)

    real_executor.execute = wrapped_execute  # type: ignore[method-assign]
    tool = toolspec_to_function_tool(spec, real_executor)
    ctx = _ctx()
    await tool.invoke(ctx, {"query": "x"})
    assert captured[0] is ctx


# ---------------------------------------------------------------------------
# function_tools_from_registry
# ---------------------------------------------------------------------------


def _registry_with_specs():
    registry = ToolRegistry()
    registry.register(
        _make_spec("a.read", SafetyClass.READ_ONLY),
        lambda *, query, limit=10: {"q": query},
    )
    registry.register(
        _make_spec("b.write", SafetyClass.LOCAL_WRITE),
        lambda *, query, limit=10: {"q": query},
    )
    registry.register(
        _make_spec("c.danger", SafetyClass.DESTRUCTIVE),
        lambda *, query, limit=10: {"q": query},
    )
    executor = ToolExecutor(registry, policy=ToolPolicy.normal())
    return registry, executor


def test_bulk_convert_all_specs():
    registry, executor = _registry_with_specs()
    tools = function_tools_from_registry(registry, executor)
    names = {t.name for t in tools}
    assert names == {"a.read", "b.write", "c.danger"}


def test_only_safety_filter():
    registry, executor = _registry_with_specs()
    tools = function_tools_from_registry(registry, executor, only_safety=[SafetyClass.READ_ONLY])
    assert [t.name for t in tools] == ["a.read"]


def test_exclude_tool_ids():
    registry, executor = _registry_with_specs()
    tools = function_tools_from_registry(registry, executor, exclude_tool_ids=["c.danger"])
    assert "c.danger" not in {t.name for t in tools}
    assert len(tools) == 2


def test_only_safety_filter_destructive_default_approval():
    registry, executor = _registry_with_specs()
    tools = function_tools_from_registry(registry, executor, only_safety=[SafetyClass.DESTRUCTIVE])
    assert tools[0].needs_approval is True


def test_explicit_needs_approval_override_in_bulk():
    registry, executor = _registry_with_specs()
    tools = function_tools_from_registry(registry, executor, needs_approval=False)
    for t in tools:
        assert t.needs_approval is False


# ---------------------------------------------------------------------------
# End-to-end through the Runner
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_can_call_governed_tool():
    from brain.kernel.agent_definition import AgentDefinition
    from brain.kernel.runner import ModelReply, ModelToolCall, Runner

    spec = _make_spec()
    registry, executor = _build_registry_with(spec, lambda *, query, limit=10: {"hits": [query]})
    tool = toolspec_to_function_tool(spec, executor)

    seq = [
        ModelReply(
            tool_calls=[ModelToolCall(name="vault.search", arguments={"query": "x"}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="found x"),
    ]
    idx = {"n": 0}

    async def model(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    agent = AgentDefinition(name="researcher", tools=[tool])
    result = await Runner.run(agent, "search", model_call_fn=model)
    assert result.final_output == "found x"
    assert result.tool_use.call_count("vault.search") == 1
