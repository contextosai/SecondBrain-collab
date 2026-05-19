"""Tests for the MCP → FunctionTool adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.kernel.mcp_adapter import (
    function_tools_from_mcp_catalog,
    function_tools_from_mcp_client,
    mcp_tool_to_function_tool,
)
from brain.kernel.run_context import RunContext
from brain.kernel.tool import ToolExecutionError


def _ctx() -> RunContext:
    return RunContext(agent_name="t")


@dataclass(frozen=True)
class _FakeMCPTool:
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    annotations: dict[str, Any] = field(default_factory=dict)


class _FakeMCPClient:
    """Records calls; returns scripted tool listings."""

    def __init__(
        self,
        catalog: dict[str, list[_FakeMCPTool]],
        results: dict[tuple[str, str], Any] | None = None,
    ) -> None:
        self.catalog = catalog
        self.results = results or {}
        self.invocations: list[tuple[str, str, dict[str, Any]]] = []

    def list_tools(self, *, server: str | None = None):
        if server is None:
            return self.catalog
        return {server: self.catalog.get(server, [])}

    def call_tool(self, *, server: str, tool_name: str, arguments: dict[str, Any]):
        self.invocations.append((server, tool_name, dict(arguments)))
        if (server, tool_name) in self.results:
            value = self.results[(server, tool_name)]
            if isinstance(value, Exception):
                raise value
            return value
        return {"server": server, "tool": tool_name, "args": arguments}


# ---------------------------------------------------------------------------
# mcp_tool_to_function_tool
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wraps_basic_mcp_tool_and_invokes():
    client = _FakeMCPClient(catalog={})
    mcp_tool = _FakeMCPTool(
        name="search",
        description="search the docs",
        input_schema={
            "type": "object",
            "properties": {"q": {"type": "string"}},
            "required": ["q"],
        },
    )
    tool = mcp_tool_to_function_tool(mcp_tool, server="docs", caller=client.call_tool)
    assert tool.name == "search"
    assert tool.description == "search the docs"

    result = await tool.invoke(_ctx(), {"q": "alpha"})
    assert client.invocations == [("docs", "search", {"q": "alpha"})]
    assert result == {"server": "docs", "tool": "search", "args": {"q": "alpha"}}


@pytest.mark.asyncio
async def test_caller_failure_surfaces_as_tool_execution_error():
    client = _FakeMCPClient(
        catalog={},
        results={("docs", "search"): RuntimeError("server down")},
    )
    tool = mcp_tool_to_function_tool(
        _FakeMCPTool(name="search"),
        server="docs",
        caller=client.call_tool,
    )
    with pytest.raises(ToolExecutionError, match="server down"):
        await tool.invoke(_ctx(), {})


def test_name_prefix_disambiguates():
    tool = mcp_tool_to_function_tool(
        _FakeMCPTool(name="search"),
        server="docs",
        caller=lambda **k: None,
        name_prefix="docs.",
    )
    assert tool.name == "docs.search"


def test_needs_approval_from_annotations():
    tool = mcp_tool_to_function_tool(
        _FakeMCPTool(name="exec", annotations={"requiresApproval": True}),
        server="shell",
        caller=lambda **k: None,
    )
    assert tool.needs_approval is True


def test_explicit_needs_approval_override_wins():
    tool = mcp_tool_to_function_tool(
        _FakeMCPTool(name="exec", annotations={"requiresApproval": True}),
        server="shell",
        caller=lambda **k: None,
        needs_approval=False,
    )
    assert tool.needs_approval is False


def test_default_description_when_blank():
    tool = mcp_tool_to_function_tool(
        _FakeMCPTool(name="t", description=""),
        server="srv",
        caller=lambda **k: None,
    )
    assert "MCP tool" in tool.description
    assert "srv" in tool.description


def test_empty_input_schema_becomes_strict_object():
    tool = mcp_tool_to_function_tool(
        _FakeMCPTool(name="ping", input_schema={}),
        server="srv",
        caller=lambda **k: None,
    )
    assert tool.params_json_schema["type"] == "object"
    assert tool.params_json_schema["additionalProperties"] is False


def test_metadata_carries_server_and_tool_name():
    tool = mcp_tool_to_function_tool(
        _FakeMCPTool(name="search"),
        server="docs",
        caller=lambda **k: None,
        name_prefix="docs.",
    )
    assert tool.metadata == {
        "mcp_server": "docs",
        "mcp_tool_name": "search",
        "via": "mcp_adapter",
    }


@pytest.mark.asyncio
async def test_async_caller_supported():
    async def async_caller(*, server, tool_name, arguments):
        return {"async": True, "server": server, "tool": tool_name}

    tool = mcp_tool_to_function_tool(
        _FakeMCPTool(name="t"),
        server="srv",
        caller=async_caller,
    )
    result = await tool.invoke(_ctx(), {})
    assert result == {"async": True, "server": "srv", "tool": "t"}


# ---------------------------------------------------------------------------
# function_tools_from_mcp_client
# ---------------------------------------------------------------------------


def test_lists_and_wraps_all_tools_from_server():
    client = _FakeMCPClient(
        catalog={
            "docs": [
                _FakeMCPTool(name="search"),
                _FakeMCPTool(name="fetch"),
            ]
        }
    )
    tools = function_tools_from_mcp_client(client, server="docs")
    assert {t.name for t in tools} == {"search", "fetch"}


def test_only_tool_names_filter():
    client = _FakeMCPClient(
        catalog={
            "docs": [
                _FakeMCPTool(name="search"),
                _FakeMCPTool(name="fetch"),
                _FakeMCPTool(name="delete"),
            ]
        }
    )
    tools = function_tools_from_mcp_client(
        client, server="docs", only_tool_names=["search", "fetch"]
    )
    assert {t.name for t in tools} == {"search", "fetch"}


def test_name_prefix_applied_in_bulk():
    client = _FakeMCPClient(catalog={"docs": [_FakeMCPTool(name="search")]})
    tools = function_tools_from_mcp_client(client, server="docs", name_prefix="docs.")
    assert tools[0].name == "docs.search"


# ---------------------------------------------------------------------------
# function_tools_from_mcp_catalog
# ---------------------------------------------------------------------------


def test_catalog_fans_out_across_servers():
    client = _FakeMCPClient(
        catalog={
            "docs": [_FakeMCPTool(name="search")],
            "shell": [_FakeMCPTool(name="exec")],
        }
    )
    tools = function_tools_from_mcp_catalog(client)
    assert {t.name for t in tools} == {"search", "exec"}


def test_catalog_name_prefix_per_server():
    client = _FakeMCPClient(
        catalog={
            "docs": [_FakeMCPTool(name="search")],
            "shell": [_FakeMCPTool(name="search")],
        }
    )
    tools = function_tools_from_mcp_catalog(
        client,
        name_prefix_per_server=lambda s: f"{s}.",
    )
    names = {t.name for t in tools}
    assert names == {"docs.search", "shell.search"}


def test_catalog_skips_duplicate_names_without_prefix(caplog):
    """When two servers expose the same tool name and no prefix is set,
    only the first one survives."""
    client = _FakeMCPClient(
        catalog={
            "docs": [_FakeMCPTool(name="search")],
            "shell": [_FakeMCPTool(name="search")],
        }
    )
    import logging

    with caplog.at_level(logging.WARNING, logger="brain.kernel.mcp_adapter"):
        tools = function_tools_from_mcp_catalog(client)
    assert len(tools) == 1
    assert tools[0].metadata["mcp_server"] in {"docs", "shell"}
    assert any("duplicate tool name" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# End-to-end through the Runner
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_can_call_mcp_tool():
    from brain.kernel.agent_definition import AgentDefinition
    from brain.kernel.runner import ModelReply, ModelToolCall, Runner

    client = _FakeMCPClient(
        catalog={"docs": [_FakeMCPTool(name="search")]},
        results={("docs", "search"): {"hits": ["doc1", "doc2"]}},
    )
    tools = function_tools_from_mcp_client(client, server="docs")

    seq = [
        ModelReply(
            tool_calls=[ModelToolCall(name="search", arguments={"q": "x"}, call_id="c1")],
            finish_reason="tool_calls",
        ),
        ModelReply(content="2 hits"),
    ]
    idx = {"n": 0}

    async def model(ctx, agent, items):
        i = idx["n"]
        idx["n"] = i + 1
        return seq[min(i, len(seq) - 1)]

    agent = AgentDefinition(name="researcher", tools=tools)
    result = await Runner.run(agent, "search please", model_call_fn=model)
    assert result.final_output == "2 hits"
    assert client.invocations[0][1] == "search"
