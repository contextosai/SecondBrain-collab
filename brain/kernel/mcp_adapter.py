"""Bridge MCP server tools into the kernel as :class:`FunctionTool`s.

The Model Context Protocol lets external processes expose tools to an
agent. SecondBrain already has an :class:`MCPClient` (in
:mod:`brain.mcp.client`) that lists tools per server and invokes them.
This module wraps each MCP tool as a kernel :class:`FunctionTool` so a
:class:`Runner` can call it like any local tool.

Entry points:

* :func:`mcp_tool_to_function_tool(mcp_tool, server, *, caller, ...)` —
  wrap a single :class:`MCPTool` against a ``caller`` callable that
  invokes it (typically ``client.call_tool``).
* :func:`function_tools_from_mcp_client(client, server, *, ...)` —
  list every tool on a server and bulk-wrap.
* :func:`function_tools_from_mcp_catalog(client, *, ...)` —
  fan out across every server the client knows about.

The wrapper:

1. Uses ``mcp_tool.input_schema`` directly as the JSON schema
   (run through :func:`ensure_strict_json_schema` so providers
   accept it).
2. Optionally prefixes the kernel-visible name (so two servers can
   expose tools with the same name without collision).
3. Annotates ``needs_approval`` from
   ``mcp_tool.annotations["requiresApproval"]`` when present, or from
   the per-call override.
4. Blocking ``call_tool`` runs on a worker thread via
   :func:`asyncio.to_thread`; failures surface as
   :class:`ToolExecutionError`.

The ``caller`` indirection keeps the adapter unit-testable without
importing the live :class:`MCPClient` — tests pass a fake.

Example::

    from brain.mcp.client import MCPClient
    from brain.kernel.mcp_adapter import function_tools_from_mcp_client
    from brain.kernel import AgentDefinition, Runner

    client = MCPClient(settings)
    tools = function_tools_from_mcp_client(
        client,
        server="secondbrain",
        name_prefix="sb.",
    )
    agent = AgentDefinition(name="research", tools=tools)
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Iterable
from typing import Any, Protocol

from brain.kernel.contracts import ToolCapabilities
from brain.kernel.run_context import RunContext
from brain.kernel.strict_schema import ensure_strict_json_schema
from brain.kernel.tool import FunctionTool, ToolExecutionError

__all__ = [
    "MCPCaller",
    "MCPToolLike",
    "function_tools_from_mcp_catalog",
    "function_tools_from_mcp_client",
    "mcp_tool_to_function_tool",
]


class MCPToolLike(Protocol):
    """Duck-typed shape of an MCP tool descriptor."""

    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]


class MCPCaller(Protocol):
    """Async or sync callable that invokes an MCP tool and returns a result."""

    def __call__(self, *, server: str, tool_name: str, arguments: dict[str, Any]) -> Any: ...


def _coerce_input_schema(input_schema: dict[str, Any] | None, *, strict: bool) -> dict[str, Any]:
    """Use the MCP-declared schema directly, falling back to empty object."""
    schema = dict(input_schema) if input_schema else {}
    # MCP spec guarantees object schemas at top level but some servers
    # ship empty {} which our strict normaliser then expands to the
    # canonical empty object.
    if "type" not in schema and "properties" not in schema:
        schema = {"type": "object", "properties": {}}
    if strict:
        schema = ensure_strict_json_schema(schema)
    return schema


def _resolve_needs_approval(
    annotations: dict[str, Any] | None,
    override: bool | Callable[[RunContext, dict[str, Any]], bool] | None,
) -> bool | Callable[[RunContext, dict[str, Any]], bool]:
    if override is not None:
        return override
    if annotations and annotations.get("requiresApproval"):
        return True
    return False


def mcp_tool_to_function_tool(
    mcp_tool: MCPToolLike,
    *,
    server: str,
    caller: MCPCaller,
    name_prefix: str = "",
    needs_approval: bool | Callable[[RunContext, dict[str, Any]], bool] | None = None,
    strict_json_schema: bool = True,
    capabilities: ToolCapabilities | None = None,
) -> FunctionTool:
    """Wrap a single MCP tool descriptor as a :class:`FunctionTool`.

    ``caller`` is invoked with keyword args ``(server, tool_name,
    arguments)``; sync or async are both accepted. The MCP response is
    returned to the calling agent verbatim — adapters that need to
    coerce it (e.g. flatten ``content[0].text`` for LLM consumption)
    can wrap this tool's ``func`` afterwards.

    Capability hints follow the MCP ``annotations`` quartet
    (``destructiveHint``/``readOnlyHint``/``idempotentHint``/``openWorldHint``)
    via :meth:`ToolCapabilities.from_mcp_annotations`. Hints missing from
    the server's descriptor fall back to the conservative defaults on
    :class:`ToolCapabilities`. Pass ``capabilities=`` to override (e.g.
    when wrapping a server that ships no annotations but you know the
    tool's real shape).
    """
    full_name = f"{name_prefix}{mcp_tool.name}" if name_prefix else mcp_tool.name
    description = mcp_tool.description or f"MCP tool {mcp_tool.name!r} on server {server!r}"
    json_schema = _coerce_input_schema(
        getattr(mcp_tool, "input_schema", None), strict=strict_json_schema
    )
    annotations = getattr(mcp_tool, "annotations", None)
    approval_decision = _resolve_needs_approval(annotations, needs_approval)
    resolved_capabilities = (
        capabilities
        if capabilities is not None
        else ToolCapabilities.from_mcp_annotations(annotations)
    )

    async def _invoke(ctx: RunContext, **arguments: Any) -> Any:
        args_dict = dict(arguments)
        try:
            if inspect.iscoroutinefunction(caller):
                result = await caller(  # type: ignore[misc]
                    server=server, tool_name=mcp_tool.name, arguments=args_dict
                )
            else:
                # Sync caller — offload to a thread so we don't block.
                def _call() -> Any:
                    return caller(server=server, tool_name=mcp_tool.name, arguments=args_dict)

                result = await asyncio.to_thread(_call)
                if inspect.isawaitable(result):
                    result = await result
        except Exception as exc:  # noqa: BLE001
            raise ToolExecutionError(
                f"MCP tool {mcp_tool.name!r} on server {server!r} failed: {exc}"
            ) from exc
        return result

    # Synthesise a FuncSchema by hand because there is no real Python
    # signature to introspect — the schema and runtime behaviour come
    # from the MCP tool descriptor.
    from brain.kernel.function_schema import FuncSchema
    from pydantic import BaseModel, create_model

    properties = json_schema.get("properties", {}) if isinstance(json_schema, dict) else {}
    required = set(json_schema.get("required", []) if isinstance(json_schema, dict) else [])
    field_defs: dict[str, Any] = {}
    type_map = {
        "string": str,
        "integer": int,
        "number": float,
        "boolean": bool,
        "object": dict,
        "array": list,
    }
    for name, prop in properties.items():
        py_type = type_map.get(
            prop.get("type", "string") if isinstance(prop, dict) else "string", Any
        )
        if name in required:
            field_defs[name] = (py_type, ...)
        else:
            field_defs[name] = (py_type, None)
    model: type[BaseModel] = create_model(
        f"{full_name.replace('.', '_').replace('-', '_')}_args",
        __base__=BaseModel,
        **field_defs,
    )

    import inspect as _inspect

    fake_params = [
        _inspect.Parameter(
            "ctx", kind=_inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=RunContext
        )
    ] + [
        _inspect.Parameter(
            name,
            kind=_inspect.Parameter.KEYWORD_ONLY,
            default=(_inspect.Parameter.empty if name in required else None),
        )
        for name in properties
    ]
    fake_signature = _inspect.Signature(fake_params)

    schema_obj = FuncSchema(
        name=full_name,
        description=description,
        params_pydantic_model=model,
        params_json_schema=json_schema,
        signature=fake_signature,
        takes_context=True,
        strict_json_schema=strict_json_schema,
    )

    return FunctionTool(
        name=full_name,
        description=description,
        schema=schema_obj,
        func=_invoke,
        needs_approval=approval_decision,
        metadata={
            "mcp_server": server,
            "mcp_tool_name": mcp_tool.name,
            "via": "mcp_adapter",
        },
        capabilities=resolved_capabilities,
    )


def function_tools_from_mcp_client(
    client: Any,
    *,
    server: str,
    name_prefix: str = "",
    only_tool_names: Iterable[str] | None = None,
    needs_approval: bool | Callable[[RunContext, dict[str, Any]], bool] | None = None,
    strict_json_schema: bool = True,
    capabilities: ToolCapabilities | None = None,
) -> list[FunctionTool]:
    """List every tool on *server* and wrap each as a :class:`FunctionTool`.

    ``client`` must expose ``list_tools(*, server)`` and ``call_tool(*,
    server, tool_name, arguments)`` — the existing
    :class:`brain.mcp.client.MCPClient` does. Pass ``only_tool_names``
    to keep just a subset. ``capabilities`` overrides the per-tool
    hints derived from each MCP descriptor's ``annotations``; pass
    ``None`` to honour the descriptor's hints.
    """
    listings = client.list_tools(server=server)
    tools: list[FunctionTool] = []
    allowed = set(only_tool_names) if only_tool_names is not None else None

    for server_name, mcp_tools in listings.items():
        # client.list_tools may return either a single-server dict (when
        # called with server=...) or a multi-server dict. Iterate both
        # shapes uniformly.
        if server_name != server and server is not None and len(listings) > 1:
            continue
        for mcp_tool in mcp_tools:
            if allowed is not None and mcp_tool.name not in allowed:
                continue
            tools.append(
                mcp_tool_to_function_tool(
                    mcp_tool,
                    server=server_name,
                    caller=client.call_tool,
                    name_prefix=name_prefix,
                    needs_approval=needs_approval,
                    strict_json_schema=strict_json_schema,
                    capabilities=capabilities,
                )
            )
    return tools


def function_tools_from_mcp_catalog(
    client: Any,
    *,
    name_prefix_per_server: Callable[[str], str] | None = None,
    needs_approval: bool | Callable[[RunContext, dict[str, Any]], bool] | None = None,
    strict_json_schema: bool = True,
    capabilities: ToolCapabilities | None = None,
) -> list[FunctionTool]:
    """Wrap every tool across every server the client knows about.

    Pass ``name_prefix_per_server`` to disambiguate same-named tools
    across servers (default: no prefix). Tools whose names collide
    after prefixing keep the first wrapper; the rest are dropped with
    a warning logged via the standard ``logging`` module.
    """
    import logging

    log = logging.getLogger(__name__)
    listings = client.list_tools(server=None)
    out: list[FunctionTool] = []
    seen: set[str] = set()
    for server_name, mcp_tools in listings.items():
        prefix = name_prefix_per_server(server_name) if name_prefix_per_server else ""
        for mcp_tool in mcp_tools:
            full_name = f"{prefix}{mcp_tool.name}" if prefix else mcp_tool.name
            if full_name in seen:
                log.warning(
                    "mcp_adapter: skipping duplicate tool name %r (from server %r)",
                    full_name,
                    server_name,
                )
                continue
            seen.add(full_name)
            out.append(
                mcp_tool_to_function_tool(
                    mcp_tool,
                    server=server_name,
                    caller=client.call_tool,
                    name_prefix=prefix,
                    needs_approval=needs_approval,
                    strict_json_schema=strict_json_schema,
                    capabilities=capabilities,
                )
            )
    return out
