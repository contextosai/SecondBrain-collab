"""MCP host runtime for configured MCP servers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from brain.mcp.protocol import (
    MCP_PROTOCOL_VERSION,
    normalize_protocol_version,
    protocol_mismatch_message,
    protocol_versions_match,
)

from .models import MCPCallResult, MCPPrompt, MCPResource, MCPServerConfig, MCPServerStatus, MCPTool
from .transports import MCPTransport, StdioMCPTransport, StreamableHTTPMCPTransport

TransportFactory = Callable[[MCPServerConfig], MCPTransport]


@dataclass
class MCPHost:
    """Host that manages MCP server registry and call routing."""

    protocol_version: str
    servers: dict[str, MCPServerConfig]
    transport_factory: TransportFactory | None = None
    _transports: dict[str, MCPTransport] = field(default_factory=dict, init=False, repr=False)

    @classmethod
    def from_configs(
        cls,
        protocol_version: str,
        server_configs: list[dict[str, Any]] | list[MCPServerConfig] | None,
        transport_factory: TransportFactory | None = None,
    ) -> "MCPHost":
        items: dict[str, MCPServerConfig] = {}
        for entry in server_configs or []:
            cfg = entry if isinstance(entry, MCPServerConfig) else _coerce_server_config(entry)
            items[cfg.name] = cfg
        return cls(
            protocol_version=protocol_version, servers=items, transport_factory=transport_factory
        )

    def list_servers(self) -> list[MCPServerStatus]:
        statuses = [self.server_status(cfg.name) for cfg in self.servers.values()]
        return sorted(statuses, key=lambda s: s.server)

    def server_status(self, server: str) -> MCPServerStatus:
        return self._server_status(self._require_server(server))

    def list_tools(self, server: str | None = None) -> dict[str, list[MCPTool]]:
        selected = [self._require_server(server)] if server else list(self.servers.values())
        result: dict[str, list[MCPTool]] = {}
        for cfg in selected:
            if not cfg.enabled:
                result[cfg.name] = []
                continue
            if not self._server_status(cfg).compatible:
                result[cfg.name] = []
                continue
            transport = self._transport_for(cfg)
            try:
                result[cfg.name] = transport.list_tools()
            except Exception:
                result[cfg.name] = []
        return result

    def list_resources(self, server: str | None = None) -> dict[str, list[MCPResource]]:
        selected = [self._require_server(server)] if server else list(self.servers.values())
        result: dict[str, list[MCPResource]] = {}
        for cfg in selected:
            if not cfg.enabled:
                result[cfg.name] = []
                continue
            if not self._server_status(cfg).compatible:
                result[cfg.name] = []
                continue
            transport = self._transport_for(cfg)
            try:
                result[cfg.name] = transport.list_resources()
            except Exception:
                result[cfg.name] = []
        return result

    def read_resource(self, *, server: str, uri: str) -> dict[str, Any]:
        cfg = self._require_server(server)
        if not cfg.enabled:
            return {"error": "server disabled", "error_code": "MCP_SERVER_DISABLED"}
        status = self._server_status(cfg)
        if not status.compatible:
            return {"error": status.reason, "error_code": "MCP_PROTOCOL_MISMATCH"}
        transport = self._transport_for(cfg)
        try:
            return transport.read_resource(uri)
        except Exception as exc:
            return {"error": str(exc), "error_code": "MCP_RESOURCE_READ_FAILED"}

    def list_prompts(self, server: str | None = None) -> dict[str, list[MCPPrompt]]:
        selected = [self._require_server(server)] if server else list(self.servers.values())
        result: dict[str, list[MCPPrompt]] = {}
        for cfg in selected:
            if not cfg.enabled:
                result[cfg.name] = []
                continue
            if not self._server_status(cfg).compatible:
                result[cfg.name] = []
                continue
            transport = self._transport_for(cfg)
            try:
                result[cfg.name] = transport.list_prompts()
            except Exception:
                result[cfg.name] = []
        return result

    def get_prompt(self, *, server: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        cfg = self._require_server(server)
        if not cfg.enabled:
            return {"error": "server disabled", "error_code": "MCP_SERVER_DISABLED"}
        status = self._server_status(cfg)
        if not status.compatible:
            return {"error": status.reason, "error_code": "MCP_PROTOCOL_MISMATCH"}
        transport = self._transport_for(cfg)
        try:
            return transport.get_prompt(name, arguments)
        except Exception as exc:
            return {"error": str(exc), "error_code": "MCP_PROMPT_GET_FAILED"}

    def call_tool(self, *, server: str, tool_name: str, arguments: dict[str, Any]) -> MCPCallResult:
        cfg = self._require_server(server)
        if not cfg.enabled:
            return MCPCallResult(
                ok=False, error_code="MCP_SERVER_DISABLED", error_message="server disabled"
            )
        status = self._server_status(cfg)
        if not status.compatible:
            return MCPCallResult(
                ok=False,
                error_code="MCP_PROTOCOL_MISMATCH",
                error_message=f"{status.reason}; update config to use a pinned matching protocol",
            )
        transport = self._transport_for(cfg)
        try:
            return transport.call_tool(tool_name, arguments)
        except Exception as exc:
            return MCPCallResult(
                ok=False,
                error_code="MCP_CALL_FAILED",
                error_message=str(exc),
                retryable=False,
            )

    def _transport_for(self, cfg: MCPServerConfig) -> MCPTransport:
        cached = self._transports.get(cfg.name)
        if cached is not None:
            return cached
        if self.transport_factory is not None:
            transport = self.transport_factory(cfg)
        elif cfg.transport == "stdio":
            transport = StdioMCPTransport(cfg)
        else:
            transport = StreamableHTTPMCPTransport(cfg)
        self._transports[cfg.name] = transport
        return transport

    def close(self) -> None:
        for transport in self._transports.values():
            try:
                transport.close()
            except Exception:
                continue
        self._transports.clear()

    def _require_server(self, name: str | None) -> MCPServerConfig:
        if not name:
            raise ValueError("server name is required")
        cfg = self.servers.get(name)
        if cfg is None:
            raise ValueError(f"Unknown MCP server: {name}")
        return cfg

    def _server_status(self, cfg: MCPServerConfig) -> MCPServerStatus:
        compatible = cfg.protocol == "mcp" and protocol_versions_match(
            cfg.protocol_version, self.protocol_version
        )
        reason = ""
        if cfg.protocol != "mcp":
            reason = f"unsupported protocol: {cfg.protocol}"
        elif not compatible:
            reason = (
                "protocol mismatch "
                f"({protocol_mismatch_message(server_protocol_version=cfg.protocol_version, expected_protocol_version=self.protocol_version)})"  # noqa: E501
            )
        return MCPServerStatus(
            server=cfg.name,
            enabled=cfg.enabled,
            protocol_version=cfg.protocol_version,
            transport=cfg.transport,
            compatible=compatible,
            reason=reason,
        )


def _coerce_server_config(payload: dict[str, Any]) -> MCPServerConfig:
    return MCPServerConfig(
        name=str(payload.get("name", "")),
        protocol=str(payload.get("protocol", "mcp")),
        protocol_version=normalize_protocol_version(
            payload.get("protocol_version", MCP_PROTOCOL_VERSION)
        ),
        transport=str(payload.get("transport", "stdio")),
        command=payload.get("command"),
        args=tuple(str(v) for v in payload.get("args") or ()),
        url=payload.get("url"),
        headers={str(k): str(v) for k, v in (payload.get("headers") or {}).items()},
        auth_token_env=payload.get("auth_token_env"),
        enabled=bool(payload.get("enabled", True)),
        capabilities=tuple(str(v) for v in payload.get("capabilities") or ("tools",)),
        stdio_allowed_commands=tuple(str(v) for v in payload.get("stdio_allowed_commands") or ()),
        manifest_digest=str(payload.get("manifest_digest", "") or ""),
        manifest_signature=str(payload.get("manifest_signature", "") or ""),
        sandbox_profile=str(payload.get("sandbox_profile", "restricted") or "restricted"),
        sandbox_cwd=payload.get("sandbox_cwd"),
        client_consent=str(payload.get("client_consent", "") or ""),
        client_consent_required=bool(payload.get("client_consent_required", True)),
    )
