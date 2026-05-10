"""Normalize MCP capabilities into SecondBrain canonical contracts."""

from __future__ import annotations

from typing import Any

from brain.adapters.mcp import MCPPrompt, MCPResource, MCPTool

from .models import CapabilityKind, CanonicalCapability, RegisteredMCPServer
from .policy import auth_meta, cost_meta, prompt_safety, resource_safety, tool_safety


def tool_to_capability(server: RegisteredMCPServer, tool: MCPTool) -> CanonicalCapability:
    safety = tool_safety(server, tool.annotations)
    return CanonicalCapability(
        provider=server.server_id,
        server_id=server.server_id,
        name=tool.name,
        kind=CapabilityKind.TOOL,
        title=tool.title or None,
        description=tool.description,
        input_schema=dict(tool.input_schema),
        safety=safety,
        auth=auth_meta(server),
        cost=cost_meta(server, write=not safety.read_only),
        tags=tuple(server.tags),
        raw_metadata={"annotations": dict(tool.annotations)},
    )


def resource_to_capability(
    server: RegisteredMCPServer, resource: MCPResource
) -> CanonicalCapability:
    safety = resource_safety(server, resource.annotations)
    return CanonicalCapability(
        provider=server.server_id,
        server_id=server.server_id,
        name=resource.uri,
        kind=CapabilityKind.RESOURCE,
        title=resource.title or resource.name or None,
        description=resource.description,
        output_schema={"type": "object"},
        safety=safety,
        auth=auth_meta(server),
        cost=cost_meta(server, write=False),
        tags=tuple(server.tags),
        raw_metadata={
            "uri": resource.uri,
            "mime_type": resource.mime_type,
            "annotations": dict(resource.annotations),
        },
    )


def prompt_to_capability(server: RegisteredMCPServer, prompt: MCPPrompt) -> CanonicalCapability:
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            arg.name: {"type": "string", "description": arg.description} for arg in prompt.arguments
        },
        "required": [arg.name for arg in prompt.arguments if arg.required],
    }
    return CanonicalCapability(
        provider=server.server_id,
        server_id=server.server_id,
        name=prompt.name,
        kind=CapabilityKind.PROMPT,
        title=prompt.title or None,
        description=prompt.description,
        input_schema=input_schema,
        safety=prompt_safety(server, prompt.annotations),
        auth=auth_meta(server),
        cost=cost_meta(server, write=False),
        tags=tuple(server.tags),
        raw_metadata={
            "annotations": dict(prompt.annotations),
            "arguments": [
                {"name": arg.name, "description": arg.description, "required": arg.required}
                for arg in prompt.arguments
            ],
        },
    )
