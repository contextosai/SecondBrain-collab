"""MCP protocol pinning behavior tests."""

from __future__ import annotations

from brain.config import Settings
from brain.mcp import MCPClient
from brain.adapters.mcp import MCPHost


def test_mcp_protocol_mismatch_marks_incompatible_and_blocks_call():
    host = MCPHost.from_configs(
        protocol_version="2025-11-25",
        server_configs=[
            {
                "name": "legacy",
                "protocol": "mcp",
                "protocol_version": "2024-12-01",
                "transport": "streamable_http",
                "url": "http://localhost:9999/mcp",
            }
        ],
    )

    status = host.list_servers()[0]
    assert status.compatible is False
    assert "mismatch" in status.reason

    tools = host.list_tools(server="legacy")
    assert tools["legacy"] == []

    call = host.call_tool(server="legacy", tool_name="noop", arguments={})
    assert call.ok is False
    assert call.error_code == "MCP_PROTOCOL_MISMATCH"
    assert "server=2024-12-01 host=2025-11-25" in call.error_message


def test_mcp_client_probe_server_short_circuits_on_protocol_mismatch():
    settings = Settings.model_validate(
        {
            "providers": {"default": "openai", "openai": {"api_key": "test-key"}},
            "control_plane": {
                "mcp_protocol_version": "2025-11-25",
                "mcp_servers": [
                    {
                        "name": "legacy",
                        "transport": "streamable_http",
                        "url": "http://localhost:9999/mcp",
                        "protocol_version": "2024-12-01",
                    }
                ],
            },
        }
    )
    client = MCPClient(settings)

    ok, reason = client.probe_server(server="legacy")

    assert ok is False
    assert reason == "protocol mismatch (server=2024-12-01 host=2025-11-25)"
