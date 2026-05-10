"""MCP host tests with mocked transports."""

from __future__ import annotations

from dataclasses import dataclass

from brain.adapters.mcp import (
    MCPCallResult,
    MCPHost,
    MCPPrompt,
    MCPResource,
    MCPServerConfig,
    MCPTool,
)


@dataclass
class _FakeTransport:
    server: str

    def list_tools(self):
        return [MCPTool(name=f"{self.server}_tool", description="fake")]

    def list_resources(self):
        return [MCPResource(uri=f"mcp://{self.server}/resource", name="resource")]

    def read_resource(self, uri: str):
        return {"uri": uri, "contents": [{"type": "text", "text": "hello"}]}

    def list_prompts(self):
        return [MCPPrompt(name=f"{self.server}_prompt", description="fake prompt")]

    def get_prompt(self, name: str, arguments: dict):
        return {"name": name, "arguments": arguments, "messages": []}

    def call_tool(self, tool_name: str, arguments: dict):
        return MCPCallResult(
            ok=True, output={"tool": tool_name, "args": arguments, "server": self.server}
        )


def _factory(cfg: MCPServerConfig):
    return _FakeTransport(server=cfg.name)


def test_mcp_host_lists_servers_tools_and_calls():
    host = MCPHost.from_configs(
        protocol_version="2025-11-25",
        server_configs=[
            {
                "name": "local-dev",
                "protocol": "mcp",
                "protocol_version": "2025-11-25",
                "transport": "stdio",
                "command": "echo",
            }
        ],
        transport_factory=_factory,
    )

    statuses = host.list_servers()
    assert len(statuses) == 1
    assert statuses[0].compatible is True

    tools = host.list_tools()
    assert "local-dev" in tools
    assert tools["local-dev"][0].name == "local-dev_tool"

    resources = host.list_resources()
    assert resources["local-dev"][0].uri == "mcp://local-dev/resource"

    prompt = host.get_prompt(server="local-dev", name="demo", arguments={"x": "1"})
    assert prompt["name"] == "demo"

    result = host.call_tool(server="local-dev", tool_name="sum", arguments={"a": 1, "b": 2})
    assert result.ok is True
    assert result.output["tool"] == "sum"


def test_mcp_host_server_status_and_read_paths_report_detailed_protocol_mismatch():
    host = MCPHost.from_configs(
        protocol_version="2025-11-25",
        server_configs=[
            {
                "name": "legacy",
                "protocol": "mcp",
                "protocol_version": "2024-12-01",
                "transport": "stdio",
                "command": "echo",
            }
        ],
        transport_factory=_factory,
    )

    status = host.server_status("legacy")
    assert status.compatible is False
    assert status.reason == "protocol mismatch (server=2024-12-01 host=2025-11-25)"

    resource = host.read_resource(server="legacy", uri="mcp://legacy/doc")
    assert resource == {
        "error": "protocol mismatch (server=2024-12-01 host=2025-11-25)",
        "error_code": "MCP_PROTOCOL_MISMATCH",
    }

    prompt = host.get_prompt(server="legacy", name="demo", arguments={})
    assert prompt == {
        "error": "protocol mismatch (server=2024-12-01 host=2025-11-25)",
        "error_code": "MCP_PROTOCOL_MISMATCH",
    }
