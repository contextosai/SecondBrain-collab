"""MCP host models and request/response types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from brain.mcp.protocol import MCP_PROTOCOL_VERSION


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    protocol: Literal["mcp"] = "mcp"
    protocol_version: str = MCP_PROTOCOL_VERSION
    transport: Literal["stdio", "streamable_http"] = "stdio"
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    auth_token_env: str | None = None
    enabled: bool = True
    capabilities: tuple[str, ...] = ("tools",)
    stdio_allowed_commands: tuple[str, ...] = ()
    manifest_digest: str = ""
    manifest_signature: str = ""
    sandbox_profile: str = "restricted"
    sandbox_cwd: str | None = None
    client_consent: str = ""
    client_consent_required: bool = True


@dataclass(frozen=True)
class MCPTool:
    name: str
    title: str = ""
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    annotations: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MCPResource:
    uri: str
    name: str = ""
    title: str = ""
    description: str = ""
    mime_type: str = ""
    annotations: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MCPPromptArgument:
    name: str
    description: str = ""
    required: bool = False


@dataclass(frozen=True)
class MCPPrompt:
    name: str
    title: str = ""
    description: str = ""
    arguments: tuple[MCPPromptArgument, ...] = ()
    annotations: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MCPCallResult:
    ok: bool
    output: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False


@dataclass(frozen=True)
class MCPServerStatus:
    server: str
    enabled: bool
    protocol_version: str
    transport: str
    compatible: bool
    reason: str = ""
