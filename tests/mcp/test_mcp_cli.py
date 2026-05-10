"""CLI smoke tests for MCP commands."""

from __future__ import annotations

import json

from brain.cli import app

from tests.mcp.helpers import runner


def test_mcp_list_json_when_no_servers(test_env_empty_mcp):
    _ = test_env_empty_mcp
    result = runner.invoke(app, ["mcp", "list", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert "host_protocol_version" in payload
    assert payload["servers"] == []


def test_mcp_call_unknown_server_fails(test_env):
    _ = test_env
    result = runner.invoke(app, ["mcp", "call", "missing", "tool_x", "--args-json", "{}"])
    assert result.exit_code == 1
