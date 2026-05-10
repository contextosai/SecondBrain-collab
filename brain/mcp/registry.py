"""Approved MCP server registry and config normalization."""

from __future__ import annotations

from typing import Any

from brain.config import Settings
from brain.mcp.protocol import MCP_PROTOCOL_VERSION, normalize_protocol_version

from .models import RegisteredMCPServer


class MCPServerRegistry:
    """Typed view over approved MCP server configuration."""

    def __init__(self, servers: list[RegisteredMCPServer]):
        self._servers = {server.server_id: server for server in servers if server.server_id}

    @classmethod
    def from_settings(cls, settings: Settings) -> "MCPServerRegistry":
        rows = [_coerce_server(entry) for entry in settings.control_plane.mcp_servers]
        return cls(rows)

    def list_servers(self, *, enabled_only: bool = False) -> list[RegisteredMCPServer]:
        rows = sorted(self._servers.values(), key=lambda item: item.server_id)
        if enabled_only:
            return [row for row in rows if row.enabled]
        return rows

    def get(self, server_id: str) -> RegisteredMCPServer | None:
        return self._servers.get(server_id)

    def server_ids(self, *, enabled_only: bool = False) -> tuple[str, ...]:
        return tuple(server.server_id for server in self.list_servers(enabled_only=enabled_only))

    def has(self, server_id: str, *, enabled_only: bool = False) -> bool:
        server = self.get(server_id)
        if server is None:
            return False
        if enabled_only and not server.enabled:
            return False
        return True


def _coerce_server(payload: dict[str, Any]) -> RegisteredMCPServer:
    command, args = _split_command(payload.get("command"), payload.get("args"))
    auth_token_env = str(payload.get("auth_token_env", "") or "")
    auth_mode = str(payload.get("auth_mode", "env" if auth_token_env else "none") or "none")
    allowed_kinds = _strings(payload.get("allowed_kinds")) or ("tool", "resource", "prompt")
    return RegisteredMCPServer(
        server_id=str(payload.get("id") or payload.get("name") or "").strip(),
        transport=_normalize_transport(str(payload.get("transport", "stdio") or "stdio").strip()),
        protocol_version=normalize_protocol_version(
            payload.get("protocol_version", MCP_PROTOCOL_VERSION)
        ),
        command=command,
        args=args,
        url=_coerce_optional_string(payload.get("url")),
        headers={str(key): str(value) for key, value in (payload.get("headers") or {}).items()},
        auth_mode=auth_mode,
        auth_token_env=auth_token_env,
        enabled=bool(payload.get("enabled", True)),
        trust_tier=str(payload.get("trust_tier", "reviewed") or "reviewed"),
        allowed_kinds=allowed_kinds,
        allowed_capabilities=_strings(payload.get("allowed_capabilities")),
        denied_capabilities=_strings(payload.get("denied_capabilities")),
        allowed_tools=_strings(payload.get("allowed_tools")),
        denied_tools=_strings(payload.get("denied_tools")),
        allowed_resources=_strings(payload.get("allowed_resources")),
        denied_resources=_strings(payload.get("denied_resources")),
        allowed_prompts=_strings(payload.get("allowed_prompts")),
        denied_prompts=_strings(payload.get("denied_prompts")),
        require_approval=_strings(payload.get("require_approval")),
        auth_scope=_strings(payload.get("auth_scope") or payload.get("scopes")),
        secret_refs=_strings(payload.get("secret_refs")),
        tags=_strings(payload.get("tags")),
        policy_profile=str(
            payload.get("policy_profile", "approved_write_with_approval")
            or "approved_write_with_approval"
        ),
        data_sensitivity=str(payload.get("data_sensitivity", "standard") or "standard"),
        network_zone=str(payload.get("network_zone", "default") or "default"),
        durable_ingestion_allowed=bool(payload.get("durable_ingestion_allowed", True)),
        compile_on_read=bool(payload.get("compile_on_read", False)),
        prompt_exposure_allowed=bool(payload.get("prompt_exposure_allowed", True)),
        max_payload_size=int(payload.get("max_payload_size") or 500_000),
        remote_concurrency_limit=int(
            payload.get("remote_concurrency_limit") or payload.get("max_concurrent_calls") or 4
        ),
        keepalive_enabled=bool(payload.get("keepalive_enabled", True)),
        rate_limit_hint=str(payload.get("rate_limit_hint", "") or ""),
        cooldown_seconds=int(payload.get("cooldown_seconds") or 60),
        failure_threshold=int(payload.get("failure_threshold") or 3),
        timeout_s=int(payload.get("timeout_s") or 30),
        retries=int(payload.get("retries") or payload.get("retry_count") or 2),
        stdio_allowed_commands=_strings(payload.get("stdio_allowed_commands")),
        manifest_digest=str(payload.get("manifest_digest", "") or ""),
        manifest_signature=str(payload.get("manifest_signature", "") or ""),
        sandbox_profile=str(payload.get("sandbox_profile", "restricted") or "restricted"),
        sandbox_cwd=str(payload.get("sandbox_cwd", "") or ""),
        client_consent=str(payload.get("client_consent", "") or ""),
        client_consent_required=_bool(payload.get("client_consent_required"), default=True),
    )


def _split_command(raw_command: Any, raw_args: Any) -> tuple[str | None, tuple[str, ...]]:
    if isinstance(raw_command, list):
        return None, ()
    command = _coerce_optional_string(raw_command)
    args = tuple(str(item) for item in (raw_args or ()) if str(item).strip())
    return command, args


def _coerce_optional_string(value: Any) -> str | None:
    text = str(value).strip() if value not in (None, "") else ""
    return text or None


def _strings(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, list):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    if isinstance(raw, str) and raw.strip():
        return (raw.strip(),)
    return ()


def _bool(raw: Any, *, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() not in {"0", "false", "no", "off"}
    return bool(raw)


def _normalize_transport(value: str) -> str:
    transport = value.strip().lower()
    if transport in {"remote_http", "http", "streamable_http"}:
        return "remote_http"
    return transport or "stdio"
