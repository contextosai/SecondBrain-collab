"""Tests for centralized MCP host construction from settings."""

from __future__ import annotations

import pytest

from brain.mcp.client import (
    MCPClient,
    build_mcp_host,
    configured_mcp_protocol_version,
    discovery_cache_key,
)

from tests.mcp.helpers import settings


def test_build_mcp_host_selects_requested_servers_and_resolves_auth_headers(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("REMOTE_DOCS_TOKEN", "secret-token")
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "docs",
            "transport": "remote_http",
            "url": "https://example.com/mcp",
            "auth_token_env": "REMOTE_DOCS_TOKEN",
            "enabled": True,
        },
        {
            "name": "notes",
            "transport": "stdio",
            "command": "notes-mcp",
            "enabled": False,
        },
    ]

    host = build_mcp_host(configured, server_ids=["docs"], enabled_only=True)

    assert set(host.servers) == {"docs"}
    assert host.servers["docs"].headers["Authorization"] == "Bearer secret-token"


def test_build_mcp_host_raises_for_unknown_server(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = []

    try:
        build_mcp_host(configured, server_ids=["missing"])
    except ValueError as exc:
        assert "Unknown MCP server" in str(exc)
    else:  # pragma: no cover - defensive assertion
        raise AssertionError("expected build_mcp_host to reject unknown server ids")


def test_build_mcp_host_rejects_shell_stdio_command(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "unsafe",
            "transport": "stdio",
            "command": "bash",
            "args": ["-lc", "echo unsafe"],
            "enabled": True,
        }
    ]

    with pytest.raises(ValueError, match="blocked shell command"):
        build_mcp_host(configured, server_ids=["unsafe"], enabled_only=True)


def test_build_mcp_host_rejects_unsplit_stdio_command(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "unsafe",
            "transport": "stdio",
            "command": "npx @modelcontextprotocol/server-filesystem",
            "enabled": True,
        }
    ]

    with pytest.raises(ValueError, match="single executable"):
        build_mcp_host(configured, server_ids=["unsafe"], enabled_only=True)


def test_build_mcp_host_honors_stdio_command_allowlist(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_stdio_allowed_commands = ["uvx"]
    configured.control_plane.mcp_servers = [
        {
            "name": "allowed",
            "transport": "stdio",
            "command": "uvx",
            "args": ["example-mcp"],
            "enabled": True,
            "manifest_digest": "sha256:" + "a" * 64,
            "manifest_signature": "sig:reviewed",
            "client_consent": "approved",
        },
        {
            "name": "denied",
            "transport": "stdio",
            "command": "npx",
            "args": ["example-mcp"],
            "enabled": True,
        },
    ]

    host = build_mcp_host(configured, server_ids=["allowed"], enabled_only=True)

    assert set(host.servers) == {"allowed"}
    with pytest.raises(ValueError, match="mcp_stdio_allowed_commands"):
        build_mcp_host(configured, server_ids=["denied"], enabled_only=True)


def test_build_mcp_host_requires_zero_trust_stdio_metadata(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_stdio_allowed_commands = ["uvx"]
    configured.control_plane.mcp_servers = [
        {
            "name": "unsigned",
            "transport": "stdio",
            "command": "uvx",
            "args": ["example-mcp"],
            "enabled": True,
        }
    ]

    with pytest.raises(ValueError, match="signed MCP manifest digest"):
        build_mcp_host(configured, server_ids=["unsigned"], enabled_only=True)


def test_mcp_client_statuses_report_stdio_launch_errors(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "safe",
            "transport": "remote_http",
            "url": "https://example.com/mcp",
            "enabled": True,
        },
        {
            "name": "unsafe",
            "transport": "stdio",
            "command": "bash",
            "args": ["-lc", "echo unsafe"],
            "enabled": True,
        },
    ]

    statuses = {row.server: row for row in MCPClient(configured).list_server_statuses()}

    assert statuses["safe"].compatible is True
    assert statuses["unsafe"].compatible is False
    assert "blocked shell command" in statuses["unsafe"].reason


def test_mcp_client_builds_requested_server_host_without_unrelated_unsafe_server(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "safe",
            "transport": "remote_http",
            "url": "https://example.com/mcp",
            "enabled": True,
        },
        {
            "name": "unsafe",
            "transport": "stdio",
            "command": "bash",
            "args": ["-lc", "echo unsafe"],
            "enabled": True,
        },
    ]
    client = MCPClient(configured)

    host = client._host("safe")  # noqa: SLF001 - verifies scoped host construction

    assert set(host.servers) == {"safe"}
    with pytest.raises(ValueError, match="blocked shell command"):
        client._host("unsafe")  # noqa: SLF001 - verifies unsafe server still blocks itself

    ok, reason = client.probe_server(server="unsafe")
    assert ok is False
    assert "blocked shell command" in reason

    call = client.call_tool(server="unsafe", tool_name="noop", arguments={})
    assert call.ok is False
    assert call.error_code == "MCP_CONFIG"

    resource = client.read_resource(server="unsafe", uri="example://resource")
    assert resource["error_code"] == "MCP_CONFIG"


def test_configured_protocol_version_and_cache_key_are_normalized(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_protocol_version = " 2025-11-25 "

    assert configured_mcp_protocol_version(configured) == "2025-11-25"
    assert discovery_cache_key(configured, "docs") == "docs:2025-11-25"
