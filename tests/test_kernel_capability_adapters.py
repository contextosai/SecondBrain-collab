"""Tests that ToolCapabilities flow through every tool-creation path.

Covers four bridges:

1. ``@tool`` decorator default-inference (and explicit overrides)
2. ``toolspec_adapter`` (governed ToolSpec → kernel FunctionTool)
3. ``mcp_adapter`` (MCP descriptor annotations → kernel FunctionTool)
4. ``brain/mcp/cc_server.py`` (kernel ToolCapabilities → MCP ToolAnnotations
   surfaced to remote MCP clients)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.kernel.contracts import (
    SafetyClass,
    ToolArgSchema,
    ToolCapabilities,
    ToolSpec,
)
from brain.kernel.mcp_adapter import (
    function_tools_from_mcp_catalog,
    function_tools_from_mcp_client,
    mcp_tool_to_function_tool,
)
from brain.kernel.tool import FunctionTool, tool
from brain.kernel.tooling import ToolPolicy
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.registry import ToolRegistry
from brain.kernel.toolspec_adapter import (
    function_tools_from_registry,
    toolspec_to_function_tool,
)


# ===========================================================================
# 1. @tool decorator
# ===========================================================================


def test_tool_decorator_default_caps_for_unknown_name_is_conservative():
    @tool
    def transmogrify(x: int) -> int:  # name fragment isn't in the heuristic list
        """Transmogrify x."""
        return x + 1

    assert isinstance(transmogrify, FunctionTool)
    assert transmogrify.capabilities == ToolCapabilities()


def test_tool_decorator_infers_safe_read_from_read_shaped_name():
    @tool
    def search_vault(query: str) -> list[str]:
        """Search vault."""
        return [query]

    assert search_vault.capabilities == ToolCapabilities.safe_read()


def test_tool_decorator_needs_approval_defaults_to_destructive_write():
    @tool(needs_approval=True)
    def delete_everything(target: str) -> bool:
        """Wipe target."""
        return True

    assert delete_everything.capabilities == ToolCapabilities.destructive_write()


def test_tool_decorator_explicit_capabilities_overrides_inference():
    """Explicit capabilities win over both name-inference and needs_approval defaults."""

    @tool(capabilities=ToolCapabilities.network_read())
    def search_internet(query: str) -> list[str]:
        """Web search."""
        return [query]

    # name says safe_read, but explicit override says network_read
    assert search_internet.capabilities == ToolCapabilities.network_read()
    assert search_internet.capabilities.is_open_world is True


def test_tool_decorator_predicate_needs_approval_does_not_force_destructive():
    """A callable ``needs_approval`` can't be statically inspected, so fall back
    to name-based inference rather than auto-marking the tool destructive."""

    def gate(ctx, args):
        return False

    @tool(needs_approval=gate)
    def search_logs(query: str) -> list[str]:
        """Search logs."""
        return []

    assert search_logs.capabilities == ToolCapabilities.safe_read()


def test_function_tool_capabilities_dict_property_matches_to_dict():
    @tool
    def get_user(uid: str) -> dict:
        """Get a user."""
        return {"uid": uid}

    assert get_user.capabilities_dict == get_user.capabilities.to_dict()
    assert get_user.capabilities_dict["is_read_only"] is True


def test_function_tool_metadata_field_is_NOT_capabilities_storage():
    """Regression — ensure capabilities live on a typed field, not in metadata."""

    @tool
    def get_thing(x: str) -> str:
        return x

    assert "capabilities" not in get_thing.metadata
    assert isinstance(get_thing.capabilities, ToolCapabilities)


# ===========================================================================
# 2. toolspec_adapter
# ===========================================================================


def _make_spec(
    tool_id: str = "vault.search",
    safety: SafetyClass = SafetyClass.READ_ONLY,
    capabilities: ToolCapabilities | None = None,
) -> ToolSpec:
    return ToolSpec(
        tool_id=tool_id,
        name=tool_id,
        description=f"Description for {tool_id}",
        safety_class=safety,
        capabilities=capabilities,
        args_schema=[
            ToolArgSchema(name="query", type="string", required=True, description="Query"),
        ],
    )


def _executor_with(spec: ToolSpec, fn=lambda **_: {"ok": True}) -> ToolExecutor:
    registry = ToolRegistry()
    registry.register(spec, fn)
    return ToolExecutor(registry, policy=ToolPolicy.normal())


def test_toolspec_with_no_explicit_capabilities_resolves_from_safety_class():
    """A legacy ToolSpec (capabilities=None) reports safety-class-derived hints."""

    spec = _make_spec(safety=SafetyClass.READ_ONLY)
    assert spec.capabilities is None
    assert spec.resolved_capabilities() == ToolCapabilities.safe_read()

    destructive = _make_spec(safety=SafetyClass.DESTRUCTIVE)
    assert destructive.resolved_capabilities() == ToolCapabilities.destructive_write()


def test_toolspec_with_explicit_capabilities_keeps_them():
    explicit = ToolCapabilities.network_write()
    spec = _make_spec(safety=SafetyClass.LOCAL_WRITE, capabilities=explicit)
    assert spec.capabilities == explicit
    assert spec.resolved_capabilities() == explicit


def test_toolspec_adapter_carries_capabilities_through():
    """toolspec_to_function_tool propagates ``ToolSpec.resolved_capabilities()``."""

    spec = _make_spec(safety=SafetyClass.READ_ONLY)
    ft = toolspec_to_function_tool(spec, _executor_with(spec))
    assert ft.capabilities == ToolCapabilities.safe_read()


def test_toolspec_adapter_honours_explicit_spec_capabilities():
    spec = _make_spec(safety=SafetyClass.READ_ONLY, capabilities=ToolCapabilities.network_read())
    ft = toolspec_to_function_tool(spec, _executor_with(spec))
    assert ft.capabilities == ToolCapabilities.network_read()
    assert ft.capabilities.is_open_world is True


def test_toolspec_adapter_override_capabilities_kwarg_wins():
    """An explicit ``capabilities=`` kwarg on the adapter overrides the spec."""

    spec = _make_spec(safety=SafetyClass.READ_ONLY)
    override = ToolCapabilities.destructive_write()
    ft = toolspec_to_function_tool(spec, _executor_with(spec), capabilities=override)
    assert ft.capabilities == override


def test_function_tools_from_registry_propagates_per_spec_capabilities():
    """Bulk-convert path resolves capabilities for every spec."""

    registry = ToolRegistry()
    a = _make_spec(tool_id="vault.search", safety=SafetyClass.READ_ONLY)
    b = _make_spec(tool_id="vault.delete", safety=SafetyClass.DESTRUCTIVE)
    registry.register(a, lambda **_: {})
    registry.register(b, lambda **_: {})
    executor = ToolExecutor(registry, policy=ToolPolicy.normal())

    tools = {t.name: t for t in function_tools_from_registry(registry, executor)}
    assert tools["vault.search"].capabilities == ToolCapabilities.safe_read()
    assert tools["vault.delete"].capabilities == ToolCapabilities.destructive_write()


def test_function_tools_from_registry_applies_uniform_override():
    """Passing capabilities= to the bulk converter overrides every spec uniformly."""

    registry = ToolRegistry()
    registry.register(_make_spec(tool_id="vault.search"), lambda **_: {})
    registry.register(
        _make_spec(tool_id="vault.delete", safety=SafetyClass.DESTRUCTIVE), lambda **_: {}
    )
    executor = ToolExecutor(registry, policy=ToolPolicy.normal())

    override = ToolCapabilities.network_read()
    tools = function_tools_from_registry(registry, executor, capabilities=override)
    assert all(t.capabilities == override for t in tools)


def test_registry_capabilities_snapshot_includes_every_spec():
    registry = ToolRegistry()
    a = _make_spec(tool_id="vault.search", safety=SafetyClass.READ_ONLY)
    b = _make_spec(tool_id="vault.delete", safety=SafetyClass.DESTRUCTIVE)
    registry.register(a, lambda **_: {})
    registry.register(b, lambda **_: {})

    snap = registry.capabilities_snapshot()
    assert set(snap.keys()) == {"vault.search", "vault.delete"}
    assert snap["vault.search"] == ToolCapabilities.safe_read()
    assert snap["vault.delete"] == ToolCapabilities.destructive_write()


# ===========================================================================
# 3. mcp_adapter
# ===========================================================================


@dataclass(frozen=True)
class _FakeMCPTool:
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    annotations: dict[str, Any] = field(default_factory=dict)


def _noop_caller(**_):
    return {}


def test_mcp_adapter_reads_destructive_hint():
    mcp_tool = _FakeMCPTool(name="rm", annotations={"destructiveHint": True})
    ft = mcp_tool_to_function_tool(mcp_tool, server="fs", caller=_noop_caller)
    assert ft.capabilities.is_destructive is True


def test_mcp_adapter_reads_all_four_hints():
    mcp_tool = _FakeMCPTool(
        name="web.post",
        annotations={
            "destructiveHint": True,
            "readOnlyHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    )
    ft = mcp_tool_to_function_tool(mcp_tool, server="net", caller=_noop_caller)
    assert ft.capabilities == ToolCapabilities(
        is_destructive=True,
        is_idempotent=False,
        is_read_only=False,
        is_open_world=True,
    )


def test_mcp_adapter_missing_annotations_falls_back_to_default():
    """Servers that ship no annotations get the conservative default — not
    invented richer hints. ``is_idempotent`` stays True (field default), not
    inferred from the descriptor."""

    mcp_tool = _FakeMCPTool(name="opaque", annotations={})
    ft = mcp_tool_to_function_tool(mcp_tool, server="x", caller=_noop_caller)
    assert ft.capabilities == ToolCapabilities()


def test_mcp_adapter_explicit_override_wins_over_descriptor():
    """Pass ``capabilities=`` to override the descriptor's annotations."""

    mcp_tool = _FakeMCPTool(name="rm", annotations={"destructiveHint": True})
    override = ToolCapabilities.safe_read()
    ft = mcp_tool_to_function_tool(
        mcp_tool,
        server="fs",
        caller=_noop_caller,
        capabilities=override,
    )
    assert ft.capabilities == override


class _FakeMCPClient:
    def __init__(self, catalog: dict[str, list[_FakeMCPTool]]) -> None:
        self.catalog = catalog

    def list_tools(self, *, server: str | None = None):
        if server is None:
            return self.catalog
        return {server: self.catalog.get(server, [])}

    def call_tool(self, *, server: str, tool_name: str, arguments: dict[str, Any]):
        return {"server": server, "tool": tool_name}


def test_mcp_client_bulk_wrap_propagates_capabilities():
    client = _FakeMCPClient(
        catalog={
            "docs": [
                _FakeMCPTool(name="search", annotations={"readOnlyHint": True}),
                _FakeMCPTool(
                    name="delete", annotations={"destructiveHint": True, "idempotentHint": False}
                ),
            ]
        }
    )
    tools = {t.name: t for t in function_tools_from_mcp_client(client, server="docs")}
    assert tools["search"].capabilities.is_read_only is True
    assert tools["delete"].capabilities.is_destructive is True
    assert tools["delete"].capabilities.is_idempotent is False


def test_mcp_catalog_bulk_wrap_with_override_applies_uniformly():
    client = _FakeMCPClient(
        catalog={
            "docs": [_FakeMCPTool(name="search"), _FakeMCPTool(name="delete")],
        }
    )
    override = ToolCapabilities.network_read()
    tools = function_tools_from_mcp_catalog(client, capabilities=override)
    assert all(t.capabilities == override for t in tools)


# ===========================================================================
# 4. cc_server (MCP server publishing kernel capabilities)
# ===========================================================================


def test_cc_server_annotations_helper_round_trips_caps_to_mcp_annotations():
    """``_annotations`` in cc_server builds an MCP ``ToolAnnotations`` shaped
    object whose four hints exactly mirror the kernel ToolCapabilities."""

    cc_server = pytest.importorskip("brain.mcp.cc_server")

    for caps in [
        ToolCapabilities.safe_read(),
        ToolCapabilities.local_write(),
        ToolCapabilities.destructive_write(),
        ToolCapabilities.network_read(),
        ToolCapabilities.network_write(),
    ]:
        ann = cc_server._annotations(caps, title="x")
        assert ann.readOnlyHint == caps.is_read_only
        assert ann.destructiveHint == caps.is_destructive
        assert ann.idempotentHint == caps.is_idempotent
        assert ann.openWorldHint == caps.is_open_world
        assert ann.title == "x"


def test_cc_server_registers_every_tool_with_capability_annotations():
    """Every ``@mcp.tool()`` decorator in cc_server publishes a non-None
    ToolAnnotations so MCP clients can render approval prompts accurately."""

    cc_server = pytest.importorskip("brain.mcp.cc_server")
    # FastMCP keeps registered tools on the internal tool manager
    manager = cc_server.mcp._tool_manager
    tools = manager.list_tools()
    assert tools, "cc_server registered no tools — fixture broken?"

    for t in tools:
        assert t.annotations is not None, (
            f"MCP tool {t.name!r} has no capability annotations — clients "
            "won't be able to render an accurate approval prompt."
        )
        # Every annotation should declare all four hints (None means "unset"
        # in MCP; we want kernel-derived bools so policy layers can rely on them).
        assert t.annotations.readOnlyHint is not None, t.name
        assert t.annotations.destructiveHint is not None, t.name
        assert t.annotations.idempotentHint is not None, t.name
        assert t.annotations.openWorldHint is not None, t.name


def test_cc_server_forget_tool_is_marked_destructive():
    """secondbrain_forget irreversibly removes content — must surface as destructive."""

    cc_server = pytest.importorskip("brain.mcp.cc_server")
    tools = {t.name: t for t in cc_server.mcp._tool_manager.list_tools()}
    forget = tools["secondbrain_forget"]
    assert forget.annotations.destructiveHint is True


def test_cc_server_recall_tool_is_marked_read_only():
    cc_server = pytest.importorskip("brain.mcp.cc_server")
    tools = {t.name: t for t in cc_server.mcp._tool_manager.list_tools()}
    recall = tools["secondbrain_recall"]
    assert recall.annotations.readOnlyHint is True
    assert recall.annotations.destructiveHint is False
