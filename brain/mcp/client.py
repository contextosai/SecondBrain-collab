"""Generic MCP client over the approved server registry."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from brain.adapters.mcp import (
    MCPCallResult,
    MCPHost,
    MCPPrompt,
    MCPResource,
    MCPServerStatus,
    MCPTool,
)
from brain.adapters.mcp.stdio_security import validate_stdio_command
from brain.config import Settings
from brain.mcp.protocol import normalize_protocol_version

from .auth import resolve_server_headers
from .registry import MCPServerRegistry
from .zero_trust import effective_stdio_allowlist, first_stdio_zero_trust_error


def configured_mcp_protocol_version(settings: Settings) -> str:
    return normalize_protocol_version(settings.control_plane.mcp_protocol_version)


def discovery_cache_key(settings: Settings, server_id: str) -> str:
    return f"{server_id}:{configured_mcp_protocol_version(settings)}"


def build_mcp_host(
    settings: Settings,
    *,
    server_ids: Sequence[str] | None = None,
    enabled_only: bool = False,
    transport_factory: Any | None = None,
) -> MCPHost:
    registry = MCPServerRegistry.from_settings(settings)
    selected = _select_servers(registry, server_ids=server_ids, enabled_only=enabled_only)
    _validate_stdio_servers(settings, selected)
    server_configs = [_transport_config(settings, item) for item in selected]
    return MCPHost.from_configs(
        protocol_version=configured_mcp_protocol_version(settings),
        server_configs=server_configs,
        transport_factory=transport_factory,
    )


def _select_servers(
    registry: MCPServerRegistry,
    *,
    server_ids: Sequence[str] | None,
    enabled_only: bool,
) -> list[Any]:
    if not server_ids:
        return registry.list_servers(enabled_only=enabled_only)
    selected: list[Any] = []
    for server_id in server_ids:
        server = registry.get(server_id)
        if server is None:
            raise ValueError(f"Unknown MCP server: {server_id}")
        if enabled_only and not server.enabled:
            continue
        selected.append(server)
    return selected


def _validate_stdio_servers(settings: Settings, servers: Sequence[Any]) -> None:
    for server in servers:
        error = stdio_launch_error(settings, server)
        if error:
            raise ValueError(error)


def stdio_launch_error(settings: Settings, server: Any) -> str:
    if not server.enabled or server.transport != "stdio":
        return ""
    zero_trust_error = first_stdio_zero_trust_error(settings, server)
    if zero_trust_error:
        return zero_trust_error
    try:
        validate_stdio_command(
            server_name=server.server_id,
            command=server.command,
            allowed_commands=effective_stdio_allowlist(settings, server),
            require_allowlist=True,
        )
    except ValueError as exc:
        return str(exc)
    return ""


class MCPClient:
    """High-level MCP client that connects only to approved configured servers."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.registry = MCPServerRegistry.from_settings(settings)
        self._cached_host: MCPHost | None = None
        self._server_hosts: dict[str, MCPHost] = {}

    def list_tools(self, *, server: str | None = None) -> dict[str, list[MCPTool]]:
        return self._host(server).list_tools(server=server)

    def list_server_statuses(self) -> list[Any]:
        statuses: list[MCPServerStatus] = []
        host_servers: list[Any] = []
        for server in self.registry.list_servers():
            error = stdio_launch_error(self.settings, server)
            if error:
                statuses.append(
                    MCPServerStatus(
                        server=server.server_id,
                        enabled=server.enabled,
                        protocol_version=server.protocol_version,
                        transport=server.transport,
                        compatible=False,
                        reason=error,
                    )
                )
                continue
            host_servers.append(server)
        if host_servers:
            host = _host_for_servers(
                self.settings,
                host_servers,
            )
            statuses.extend(host.list_servers())
        return sorted(statuses, key=lambda item: item.server)

    def list_resources(self, *, server: str | None = None) -> dict[str, list[MCPResource]]:
        return self._host(server).list_resources(server=server)

    def read_resource(self, *, server: str, uri: str) -> dict[str, Any]:
        try:
            return self._host(server).read_resource(server=server, uri=uri)
        except ValueError as exc:
            return {"error": str(exc), "error_code": "MCP_CONFIG"}

    def list_prompts(self, *, server: str | None = None) -> dict[str, list[MCPPrompt]]:
        return self._host(server).list_prompts(server=server)

    def get_prompt(self, *, server: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._host(server).get_prompt(server=server, name=name, arguments=arguments)
        except ValueError as exc:
            return {"error": str(exc), "error_code": "MCP_CONFIG"}

    def call_tool(self, *, server: str, tool_name: str, arguments: dict[str, Any]):
        try:
            return self._host(server).call_tool(
                server=server, tool_name=tool_name, arguments=arguments
            )
        except ValueError as exc:
            return MCPCallResult(ok=False, error_code="MCP_CONFIG", error_message=str(exc))

    def probe_server(self, *, server: str) -> tuple[bool, str]:
        try:
            host = self._host(server)
        except ValueError as exc:
            return False, str(exc)
        status = host.server_status(server)
        if not status.enabled:
            return False, "server disabled"
        if not status.compatible:
            return False, status.reason or "protocol mismatch"
        cfg = host._require_server(server)  # noqa: SLF001 - service-level health probe
        transport = host._transport_for(cfg)  # noqa: SLF001 - service-level health probe
        try:
            transport.list_tools()
            return True, "ok"
        except Exception as exc:
            return False, str(exc)

    def _host(self, server: str | None = None) -> MCPHost:
        if server:
            if self._cached_host is not None and server in self._cached_host.servers:
                return self._cached_host
            cached = self._server_hosts.get(server)
            if cached is None:
                cached = build_mcp_host(self.settings, server_ids=[server])
                self._server_hosts[server] = cached
            return cached
        if self._cached_host is None:
            self._cached_host = build_mcp_host(self.settings)
        return self._cached_host

    def close(self) -> None:
        if self._cached_host is not None:
            self._cached_host.close()
        self._cached_host = None
        for host in self._server_hosts.values():
            host.close()
        self._server_hosts.clear()


def _host_for_servers(settings: Settings, servers: Sequence[Any]) -> MCPHost:
    server_configs = [_transport_config(settings, item) for item in servers]
    return MCPHost.from_configs(
        protocol_version=configured_mcp_protocol_version(settings),
        server_configs=server_configs,
    )


def _transport_config(settings: Settings, server: Any) -> dict[str, Any]:
    config = server.to_transport_config(headers=resolve_server_headers(server))
    if server.transport == "stdio":
        config["stdio_allowed_commands"] = list(effective_stdio_allowlist(settings, server))
    return config
