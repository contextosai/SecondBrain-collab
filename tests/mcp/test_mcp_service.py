"""Tests for the high-level MCP service, policy, tracing, and context ingestion."""

from __future__ import annotations

import json
from pathlib import Path

from brain.adapters.mcp import MCPCallResult, MCPPrompt, MCPPromptArgument, MCPResource, MCPTool
from brain.cli import app
from brain.mcp import (
    CanonicalCapability,
    CapabilityKind,
    MCPDiscoveryService,
    MCPExecutor,
    MCPServerRegistry,
    SafetyMeta,
)

from tests.mcp.helpers import event_log, mcp_service, runner, settings


class _FakeVectorStore:
    def __init__(self) -> None:
        self.chunks = []

    def add_chunks(self, chunks) -> None:
        self.chunks.extend(chunks)


class _FakeFileHashStore:
    def needs_update(self, path: Path):
        return True, f"hash:{path.name}"

    def compute_hash(self, path: Path):
        return f"hash:{path.name}"

    def record_ingest(self, path: Path, content_hash: str, chunk_count: int) -> None:
        self.last = (path, content_hash, chunk_count)


def test_registry_parses_allowlists_and_denylists(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "id": "github",
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-github"],
            "auth_token_env": "GITHUB_TOKEN",
            "allowed_kinds": ["tool", "resource"],
            "allowed_tools": ["list_*"],
            "denied_tools": ["list_secrets"],
            "allowed_capabilities": ["list_*", "mcp://github/*"],
            "trust_tier": "approved",
            "timeout_s": 45,
            "retry_count": 1,
        }
    ]
    registry = MCPServerRegistry.from_settings(configured)
    server = registry.get("github")
    assert server is not None
    assert server.command == "npx"
    assert server.args == ("-y", "@modelcontextprotocol/server-github")
    assert server.allowed_kinds == ("tool", "resource")
    assert server.allowed_tools == ("list_*",)
    assert server.denied_tools == ("list_secrets",)
    assert server.allowed_capabilities == ("list_*", "mcp://github/*")
    assert server.timeout_s == 45
    assert server.retries == 1


def test_registry_rejects_list_valued_stdio_command(test_env):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "id": "github",
            "transport": "stdio",
            "command": ["npx", "-y", "@modelcontextprotocol/server-github"],
        }
    ]

    registry = MCPServerRegistry.from_settings(configured)
    server = registry.get("github")

    assert server is not None
    assert server.command is None
    assert server.args == ()


def test_discovery_normalizes_annotations_and_filters_denied_tools(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "demo",
            "transport": "stdio",
            "command": "demo",
            "enabled": True,
            "allowed_tools": ["list_*", "delete_*"],
            "denied_tools": ["delete_secret"],
            "allowed_resources": ["mcp://demo/*"],
            "allowed_prompts": ["summarize_*"],
        }
    ]
    discovery = MCPDiscoveryService(configured)
    monkeypatch.setattr(
        discovery.client,
        "list_tools",
        lambda server=None: {
            "demo": [
                MCPTool(name="list_notes", annotations={"readOnlyHint": True}),
                MCPTool(name="delete_secret", annotations={"destructiveHint": True}),
            ]
        },
    )
    monkeypatch.setattr(
        discovery.client,
        "list_resources",
        lambda server=None: {"demo": [MCPResource(uri="mcp://demo/resource", annotations={})]},
    )
    monkeypatch.setattr(
        discovery.client,
        "list_prompts",
        lambda server=None: {
            "demo": [
                MCPPrompt(name="summarize_notes", arguments=(MCPPromptArgument(name="topic"),))
            ]
        },
    )

    result = discovery.discover_results(server="demo")[0]
    names = {(cap.kind.value, cap.name) for cap in result.capabilities}
    assert ("tool", "list_notes") in names
    assert ("tool", "delete_secret") not in names
    assert ("resource", "mcp://demo/resource") in names
    assert ("prompt", "summarize_notes") in names
    tool = next(cap for cap in result.capabilities if cap.name == "list_notes")
    assert tool.safety.read_only is True
    assert tool.safety.requires_confirmation is False


def test_discovery_reports_disabled_server_when_explicitly_requested(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {"name": "demo", "transport": "stdio", "command": "demo", "enabled": False}
    ]
    discovery = MCPDiscoveryService(configured)
    monkeypatch.setattr(
        discovery.client,
        "list_tools",
        lambda server=None: (_ for _ in ()).throw(AssertionError("disabled server probed")),
    )

    result = discovery.discover_results(server="demo")

    assert len(result) == 1
    assert result[0].server_id == "demo"
    assert result[0].capabilities == ()
    assert result[0].errors == ("server_disabled",)


def test_executor_blocks_write_without_confirmation_and_emits_event(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {"name": "demo", "transport": "stdio", "command": "demo", "enabled": True}
    ]
    log = event_log(configured)
    executor = MCPExecutor(configured, event_log=log)
    capability = CanonicalCapability(
        provider="demo",
        server_id="demo",
        name="delete_note",
        kind=CapabilityKind.TOOL,
        safety=SafetyMeta(
            read_only=False,
            destructive=True,
            external_side_effects=True,
            requires_confirmation=True,
        ),
    )
    monkeypatch.setattr(executor.discovery, "find_capability", lambda **kwargs: capability)

    result = executor.call_tool(server="demo", tool_name="delete_note", arguments={"id": "1"})

    assert result.success is False
    assert result.error_code == "MCP_POLICY_BLOCKED"
    events = log.list_events(event_type="mcp.capability.denied", limit=5)
    assert events


def test_executor_retries_retryable_tool_calls_and_logs_tool_call(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {"name": "demo", "transport": "stdio", "command": "demo", "enabled": True}
    ]
    log = event_log(configured)
    executor = MCPExecutor(configured, event_log=log)
    capability = CanonicalCapability(
        provider="demo",
        server_id="demo",
        name="list_notes",
        kind=CapabilityKind.TOOL,
        safety=SafetyMeta(read_only=True, requires_confirmation=False),
    )
    monkeypatch.setattr(executor.discovery, "find_capability", lambda **kwargs: capability)
    attempts = {"count": 0}

    def _call_tool(*, server: str, tool_name: str, arguments: dict[str, object]):
        attempts["count"] += 1
        if attempts["count"] == 1:
            return MCPCallResult(
                ok=False,
                error_code="MCP_HTTP_FAILED",
                error_message="upstream unavailable",
                retryable=True,
            )
        return MCPCallResult(ok=True, output={"items": [1, 2, 3]})

    monkeypatch.setattr(executor.client, "call_tool", _call_tool)

    result = executor.call_tool(server="demo", tool_name="list_notes", arguments={})

    assert result.success is True
    assert result.retry_count_used == 1
    tool_calls = log.list_tool_calls(tool_name="mcp:demo:list_notes", limit=5)
    assert tool_calls


def test_service_can_store_resource_into_local_context(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {"name": "demo", "transport": "stdio", "command": "demo", "enabled": True}
    ]
    vector_store = _FakeVectorStore()
    file_hash_store = _FakeFileHashStore()
    service = mcp_service(
        configured,
        vector_store=vector_store,
        file_hash_store=file_hash_store,
    )
    monkeypatch.setattr(
        service.executor,
        "read_resource",
        lambda **kwargs: type(
            "_Exec",
            (),
            {
                "success": True,
                "output": {"contents": [{"type": "text", "text": "hello from resource"}]},
                "trace_id": "mcp_trace_demo",
            },
        )(),
    )

    result = service.read_resource(
        server_id="demo", resource_name="mcp://demo/resource", store=True
    )

    assert result.stored_path is not None
    assert Path(result.stored_path).exists()
    assert "hello from resource" in result.text
    assert vector_store.chunks


def test_mcp_cli_commands_use_service_surface(test_env, monkeypatch):
    _ = test_env

    class _FakeDiscoveryResult:
        errors = []

        def to_dict(self):
            return {
                "server_id": "demo",
                "capabilities": [
                    {
                        "server_id": "demo",
                        "provider": "demo",
                        "name": "list_notes",
                        "kind": "tool",
                        "safety": {"read_only": True, "requires_confirmation": False},
                    }
                ],
                "errors": [],
                "cached": False,
            }

    class _FakeResourceResult:
        def to_dict(self):
            return {
                "server_id": "demo",
                "resource_name": "mcp://demo/resource",
                "payload": {"contents": [{"type": "text", "text": "hi"}]},
                "text": "hi",
                "trace_id": "mcp_trace",
                "stored_path": None,
                "ingest_summary": None,
            }

    class _FakeService:
        def list_servers(self):
            return [
                {
                    "server_id": "demo",
                    "enabled": True,
                    "transport": "stdio",
                    "trust_tier": "reviewed",
                    "compatible": True,
                    "status_reason": "",
                }
            ]

        def discover(self, *, server_id=None, refresh=False):
            _ = (server_id, refresh)
            return [_FakeDiscoveryResult()]

        def expose_capabilities(self, **kwargs):
            _ = kwargs
            return type(
                "_Exposure",
                (),
                {
                    "selected": (
                        type(
                            "_Cap",
                            (),
                            {
                                "to_dict": lambda self: {
                                    "server_id": "demo",
                                    "provider": "demo",
                                    "name": "list_notes",
                                    "kind": "tool",
                                    "safety": {"read_only": True, "requires_confirmation": False},
                                },
                                "safety": type(
                                    "_Safety",
                                    (),
                                    {
                                        "read_only": True,
                                        "destructive": False,
                                        "requires_confirmation": False,
                                    },
                                )(),
                                "kind": type("_Kind", (), {"value": "tool"})(),
                                "name": "list_notes",
                                "description": "List notes",
                            },
                        )(),
                    ),
                    "excluded": (),
                },
            )()

        def call_tool(self, **kwargs):
            _ = kwargs
            return {
                "success": True,
                "server_id": "demo",
                "capability_name": "list_notes",
                "kind": "tool",
                "output": {"items": [1]},
                "output_preview": '{"items": [1]}',
                "policy_decision": {
                    "allowed": True,
                    "reason": "allowed",
                    "requires_confirmation": False,
                    "applied_rules": [],
                },
                "latency_ms": 5,
                "retry_count_used": 0,
                "error_code": None,
                "error_message": None,
                "trace_id": "mcp_trace",
            }

        def read_resource(self, **kwargs):
            _ = kwargs
            return _FakeResourceResult()

        def doctor(self, *, deep=False):
            _ = deep
            return {"ok": True, "servers": [{"server_id": "demo", "status": "ok", "checks": []}]}

    monkeypatch.setattr("brain.cli.mcp.get_mcp_service", lambda: _FakeService())

    servers = runner.invoke(app, ["mcp", "servers", "--json"])
    assert servers.exit_code == 0
    assert '"server_id": "demo"' in servers.stdout

    discover = runner.invoke(app, ["mcp", "discover", "demo", "--json"])
    assert discover.exit_code == 0
    assert '"name": "list_notes"' in discover.stdout

    call = runner.invoke(app, ["mcp", "call", "demo", "list_notes", "--json-input", "{}", "--json"])
    assert call.exit_code == 0
    assert '"success": true' in call.stdout.lower()

    read = runner.invoke(app, ["mcp", "read-resource", "demo", "mcp://demo/resource", "--json"])
    assert read.exit_code == 0
    assert '"text": "hi"' in read.stdout

    doctor = runner.invoke(app, ["mcp", "doctor", "--json"])
    assert doctor.exit_code == 0
    assert '"ok": true' in doctor.stdout.lower()


def test_mcp_marketplace_configure_emits_settings_loadable_snippet(test_env):
    _ = test_env

    result = runner.invoke(app, ["mcp", "marketplace", "configure", "sqlite", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert "control_plane" in payload
    assert "mcp_servers" in payload["control_plane"]
    assert payload["control_plane"]["mcp_servers"][0]["name"] == "sqlite"
