"""Agent-facing MCP capability bridge built on the high-level MCP layer."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from brain.mcp import CapabilityKind, MCPDiscoveryService, MCPExecutor, MCPService
from brain.mcp.cache import get_discovery

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry
from brain.config import Settings

_ALIAS_SCORE_THRESHOLD = 70.0
_ALIAS_MAX_COUNT = 8


def _mcp_call_surface_kind(
    registry: "AgentToolRegistry",
    arguments: dict[str, Any] | None,
) -> str:
    if arguments is None:
        return "mixed"
    server = str((arguments or {}).get("server", "")).strip()
    tool_name = str((arguments or {}).get("tool", "")).strip()
    if not server or not tool_name:
        return "mixed"
    metadata = registry._mcp_tool_metadata.get((server, tool_name))
    if metadata is not None:
        return "read" if bool(metadata.get("read_only")) else "write"
    try:
        return (
            "write"
            if mcp_tool_requires_confirmation(registry.settings, server=server, tool_name=tool_name)
            else "read"
        )
    except Exception:
        return "write"


def register_mcp_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["mcp_list_capabilities"] = ToolSpec(
        name="mcp_list_capabilities",
        description=(
            "List a narrowed subset of approved MCP tools, resources, and prompts for the current intent "  # noqa: E501
            "after normalization into SecondBrain safety metadata."
        ),
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string"},
                "kind": {"type": "string", "enum": ["tool", "resource", "prompt"]},
                "intent": {"type": "string"},
                "agent_profile": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            },
        },
        fn=lambda args: _mcp_list_capabilities(registry, args),
    )
    registry.tools["mcp_list_tools"] = ToolSpec(
        name="mcp_list_tools",
        description=(
            "List approved MCP tools only. Prefer this before mcp_call_tool so the runtime "
            "can cache read-only hints and approval requirements. Results are narrowed by intent/profile."  # noqa: E501
        ),
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string"},
                "intent": {"type": "string"},
                "agent_profile": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            },
        },
        fn=lambda args: _mcp_list_tools(registry, args),
    )
    registry.tools["mcp_call_tool"] = ToolSpec(
        name="mcp_call_tool",
        description="Call one approved MCP tool through SecondBrain policy and tracing layers.",
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string"},
                "tool": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["server", "tool"],
        },
        fn=lambda args: _mcp_call_tool(registry, args),
        surface_contract={
            "default_kind": "mixed",
            "resolver": _mcp_call_surface_kind,
            "list_status": "mixed",
            "list_notes": {
                "plan": "read-only MCP tools enabled after discovery; mutating tools blocked",
                "ask": "read-only MCP tools enabled after discovery; mutating tools require confirmation",  # noqa: E501
                "default": "MCP tool calls can be read-only or mutating depending on discovered safety metadata",  # noqa: E501
            },
        },
    )
    registry.tools["mcp_read_resource"] = ToolSpec(
        name="mcp_read_resource",
        description="Read one approved MCP resource and return its payload for context compilation.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string"},
                "uri": {"type": "string"},
            },
            "required": ["server", "uri"],
        },
        fn=lambda args: _mcp_read_resource(registry, args),
    )
    registry.tools["mcp_get_prompt"] = ToolSpec(
        name="mcp_get_prompt",
        description="Fetch one approved MCP prompt with optional prompt arguments.",
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string"},
                "prompt": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["server", "prompt"],
        },
        fn=lambda args: _mcp_get_prompt(registry, args),
    )
    registry.tools["mcp_compile_resource"] = ToolSpec(
        name="mcp_compile_resource",
        description="Read one approved MCP resource and compile it into durable local context when policy allows.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string"},
                "uri": {"type": "string"},
            },
            "required": ["server", "uri"],
        },
        fn=lambda args: _mcp_compile_resource(registry, args),
    )
    registry._write_tools.add("mcp_compile_resource")
    register_mcp_alias_tools(registry)


def register_mcp_alias_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    for capability, quality_score, reason in _eligible_alias_capabilities(registry):
        alias_name = _build_alias_name(registry, capability.server_id, capability.name)
        registry.tools[alias_name] = ToolSpec(
            name=alias_name,
            description=_alias_description(capability, quality_score=quality_score, reason=reason),
            parameters=_alias_parameters(capability),
            fn=_make_alias_tool_fn(
                registry, server_id=capability.server_id, tool_name=capability.name
            ),
        )
        registry._mcp_alias_metadata[alias_name] = {
            "server": capability.server_id,
            "tool": capability.name,
            "read_only": capability.safety.read_only,
            "reason": reason,
            "qualified_name": capability.qualified_name,
            "description": capability.description,
        }


def _mcp_list_capabilities(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    server_filter = str(arguments.get("server", "")).strip() or None
    kind_filter = str(arguments.get("kind", "")).strip().lower() or None
    intent = str(arguments.get("intent", "")).strip() or "general task"
    agent_profile = (
        str(arguments.get("agent_profile", "")).strip() or registry.settings.agents.default_profile
    )
    limit = int(arguments.get("limit") or 12)
    exposure = MCPService(registry.settings, event_log=registry.event_log).expose_capabilities(
        intent=intent,
        agent_profile=agent_profile,
        enabled_tool_sets=registry.enabled_tool_sets,
        server_id=server_filter,
        kind=kind_filter,
        limit=limit,
    )
    capabilities = list(exposure.selected)
    _cache_tool_metadata(registry, capabilities)
    return {
        "intent": intent,
        "agent_profile": agent_profile,
        "capabilities": [capability.to_dict() for capability in capabilities],
    }


def _mcp_list_tools(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    server_filter = str(arguments.get("server", "")).strip() or None
    intent = str(arguments.get("intent", "")).strip() or "general task"
    agent_profile = (
        str(arguments.get("agent_profile", "")).strip() or registry.settings.agents.default_profile
    )
    limit = int(arguments.get("limit") or 12)
    exposure = MCPService(registry.settings, event_log=registry.event_log).expose_capabilities(
        intent=intent,
        agent_profile=agent_profile,
        enabled_tool_sets=registry.enabled_tool_sets,
        server_id=server_filter,
        kind="tool",
        limit=limit,
    )
    tool_caps = [cap for cap in exposure.selected if cap.kind == CapabilityKind.TOOL]
    _cache_tool_metadata(registry, tool_caps)
    return {
        "intent": intent,
        "agent_profile": agent_profile,
        "tools": [capability.to_dict() for capability in tool_caps],
    }


def _mcp_call_tool(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    server = str(arguments.get("server", "")).strip()
    tool_name = str(arguments.get("tool", "")).strip()
    raw_tool_args = arguments.get("arguments")
    tool_args = dict(raw_tool_args) if isinstance(raw_tool_args, dict) else {}
    if not server:
        return {"error": "server is required"}
    if not tool_name:
        return {"error": "tool is required"}
    result = MCPExecutor(registry.settings, event_log=registry.event_log).call_tool(
        server=server,
        tool_name=tool_name,
        arguments=tool_args,
    )
    if hasattr(result, "to_dict"):
        payload = result.to_dict()
        if payload.get("success"):
            return dict(payload.get("output") or {})
        decision = payload.get("policy_decision") or {}
        if decision.get("requires_confirmation"):
            error_message = "Write confirmation required for tool: mcp_call_tool"
        elif str(payload.get("error_message") or "") == "capability_not_allowed_by_registry":
            error_message = "MCP tool is not allowed by config"
        else:
            error_message = (
                payload.get("error_message") or payload.get("output_preview") or "MCP call failed"
            )
        return {"error": error_message, "_mcp": payload}
    return result


def _mcp_compile_resource(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    server = str(arguments.get("server", "")).strip()
    uri = str(arguments.get("uri", "")).strip()
    if not server:
        return {"error": "server is required"}
    if not uri:
        return {"error": "uri is required"}
    service = MCPService(
        registry.settings,
        event_log=registry.event_log,
        vector_store=registry.vector_store,
        file_hash_store=registry.file_hash_store,
    )
    result = service.compile_resource(server_id=server, resource_name=uri, session_id="agent:mcp")
    if hasattr(result, "to_dict"):
        return result.to_dict()
    return result


def _mcp_read_resource(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    server = str(arguments.get("server", "")).strip()
    uri = str(arguments.get("uri", "")).strip()
    if not server:
        return {"error": "server is required"}
    if not uri:
        return {"error": "uri is required"}
    result = MCPExecutor(registry.settings, event_log=registry.event_log).read_resource(
        server=server,
        uri=uri,
    )
    if hasattr(result, "to_dict"):
        payload = result.to_dict()
        if payload.get("success"):
            return dict(payload.get("output") or {})
        return {
            "error": payload.get("error_message") or "MCP resource read failed",
            "_mcp": payload,
        }
    return result


def _mcp_get_prompt(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    server = str(arguments.get("server", "")).strip()
    prompt = str(arguments.get("prompt", "")).strip()
    raw_args = arguments.get("arguments")
    prompt_args = dict(raw_args) if isinstance(raw_args, dict) else {}
    if not server:
        return {"error": "server is required"}
    if not prompt:
        return {"error": "prompt is required"}
    result = MCPExecutor(registry.settings, event_log=registry.event_log).get_prompt(
        server=server,
        name=prompt,
        arguments=prompt_args,
    )
    if hasattr(result, "to_dict"):
        payload = result.to_dict()
        if payload.get("success"):
            return dict(payload.get("output") or {})
        return {"error": payload.get("error_message") or "MCP prompt fetch failed", "_mcp": payload}
    return result


def mcp_tool_requires_confirmation(settings: "Settings", *, server: str, tool_name: str) -> bool:
    capabilities = MCPDiscoveryService(settings).discover(server=server)
    for capability in capabilities:
        if (
            capability.kind == CapabilityKind.TOOL
            and capability.provider == server
            and capability.name == tool_name
        ):
            return capability.safety.requires_confirmation
    return True


def _discover_capabilities(registry: "AgentToolRegistry", *, server: str | None) -> list[Any]:
    return MCPDiscoveryService(registry.settings).discover(server=server)


def _cache_tool_metadata(registry: "AgentToolRegistry", capabilities: list[Any]) -> None:
    registry._mcp_tool_metadata.clear()
    for capability in capabilities:
        if capability.kind != CapabilityKind.TOOL:
            continue
        registry._mcp_tool_metadata[(capability.provider, capability.name)] = {
            "read_only": capability.safety.read_only,
            "requires_confirmation": capability.safety.requires_confirmation,
            "title": capability.title or "",
            "description": capability.description,
        }


def _eligible_alias_capabilities(registry: "AgentToolRegistry") -> list[tuple[Any, float, str]]:
    service = MCPService(registry.settings, event_log=registry.event_log)
    capabilities = [
        capability
        for capability in _cached_capabilities(registry.settings)
        if capability.kind == CapabilityKind.TOOL and capability.safety.read_only
    ]
    if not capabilities:
        return []
    try:
        pinned = service.governance.pinned_capabilities()
    except Exception:
        pinned = set()
    try:
        banned = service.governance.banned_capabilities()
    except Exception:
        banned = set()
    try:
        quality_scores = {row.qualified_name: row for row in service.capability_scores()}
    except Exception:
        quality_scores = {}
    try:
        server_scores = {row.server_id: row for row in service.server_scores()}
    except Exception:
        server_scores = {}

    selected: list[tuple[int, float, Any, str]] = []
    for capability in capabilities:
        if capability.qualified_name in banned:
            continue
        server_score = server_scores.get(capability.server_id)
        if server_score is not None and server_score.state in {"quarantined", "blocked"}:
            continue
        quality_score = quality_scores.get(capability.qualified_name)
        is_pinned = capability.qualified_name in pinned
        if not is_pinned and (
            quality_score is None or quality_score.composite_score < _ALIAS_SCORE_THRESHOLD
        ):
            continue
        reason = "pinned" if is_pinned else "high_score"
        selected.append(
            (
                1 if is_pinned else 0,
                float(quality_score.composite_score if quality_score is not None else 0.0),
                capability,
                reason,
            )
        )

    selected.sort(key=lambda item: (-item[0], -item[1], item[2].qualified_name))
    return [
        (capability, score, reason) for _, score, capability, reason in selected[:_ALIAS_MAX_COUNT]
    ]


def _cached_capabilities(settings: "Settings") -> list[Any]:
    from brain.mcp.client import discovery_cache_key

    service = MCPService(settings)
    capabilities: list[Any] = []
    for server in service.registry.list_servers(enabled_only=True):
        cache_key = discovery_cache_key(settings, server.server_id)
        cached = get_discovery(cache_key)
        if cached is None:
            continue
        capabilities.extend(cached.capabilities)
    return capabilities


def _make_alias_tool_fn(
    registry: "AgentToolRegistry",
    *,
    server_id: str,
    tool_name: str,
):
    def _run(arguments: dict[str, Any]) -> dict[str, Any]:
        result = MCPService(registry.settings, event_log=registry.event_log).call_tool(
            server_id=server_id,
            capability_name=tool_name,
            arguments=dict(arguments),
        )
        return _normalize_execution_result(
            result,
            fallback_error="MCP alias call failed",
            confirmation_error=f"Write confirmation required for tool: mcp_{server_id}_{tool_name}",
        )

    return _run


def _normalize_execution_result(
    result: Any,
    *,
    fallback_error: str,
    confirmation_error: str,
) -> dict[str, Any]:
    if hasattr(result, "to_dict"):
        payload = result.to_dict()
    elif isinstance(result, dict):
        payload = dict(result)
    else:
        return {"error": fallback_error}
    if payload.get("success"):
        return dict(payload.get("output") or {})
    decision = payload.get("policy_decision") or {}
    if decision.get("requires_confirmation"):
        error_message = confirmation_error
    elif str(payload.get("error_message") or "") == "capability_not_allowed_by_registry":
        error_message = "MCP tool is not allowed by config"
    else:
        error_message = (
            payload.get("error_message") or payload.get("output_preview") or fallback_error
        )
    return {"error": error_message, "_mcp": payload}


def _build_alias_name(registry: "AgentToolRegistry", server_id: str, tool_name: str) -> str:
    base = f"mcp_{_normalize_alias_segment(server_id)}_{_normalize_alias_segment(tool_name)}"
    if len(base) <= 64 and base not in registry.tools:
        return base
    stem = base[:58]
    idx = 2
    while True:
        candidate = f"{stem}_{idx}"
        if candidate not in registry.tools:
            return candidate
        idx += 1


def _normalize_alias_segment(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", value.strip().lower()).strip("_")
    if not slug:
        slug = "unnamed"
    if slug[0].isdigit():
        slug = f"n_{slug}"
    return slug


def _alias_parameters(capability: Any) -> dict[str, Any]:
    schema = capability.input_schema if isinstance(capability.input_schema, dict) else None
    if schema and schema.get("type") == "object":
        return schema
    return {"type": "object", "properties": {}}


def _alias_description(capability: Any, *, quality_score: float, reason: str) -> str:
    title = capability.title or capability.name
    description = (
        capability.description or "Call an approved MCP tool through SecondBrain governance."
    )
    reason_text = (
        "operator-pinned" if reason == "pinned" else f"high-value score {quality_score:.1f}"
    )
    return (
        f"Cached read-only MCP alias for {capability.server_id}.{title}. "
        f"{description} This alias was exposed from cached discovery because it is {reason_text}."
    )
