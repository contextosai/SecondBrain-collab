"""Tests for governed MCP workflows such as approvals, routing, and compilation."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console

from brain.adapters.mcp import MCPCallResult, MCPTool
from brain.agent.callbacks import TerminalCallbacks
from brain.cli import app
from brain.mcp import (
    CanonicalCapability,
    CapabilityKind,
    MCPClient,
    RegisteredMCPServer,
    SafetyMeta,
)
from brain.mcp.approvals import MCPApprovalManager
from brain.mcp.auth import auth_readiness
from brain.mcp.health import MCPHealthMonitor
from brain.mcp.registry import MCPServerRegistry
from brain.mcp.router import MCPCapabilityRouter
from brain.orchestrator.approvals import ApprovalStore

from tests.mcp.helpers import event_log, mcp_service, migrated_settings, runner, settings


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


def test_remote_registry_config_maps_to_streamable_http(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    monkeypatch.setattr(
        configured.control_plane,
        "mcp_servers",
        [
            {
                "name": "remote_docs",
                "transport": "remote_http",
                "url": "https://example.com/mcp",
                "auth_token_env": "REMOTE_DOCS_TOKEN",
                "policy_profile": "enterprise_remote",
                "prompt_exposure_allowed": False,
                "durable_ingestion_allowed": False,
                "max_payload_size": 2048,
            }
        ],
    )
    registry = MCPServerRegistry.from_settings(configured)
    server = registry.get("remote_docs")
    assert server is not None
    assert server.transport == "remote_http"
    assert server.prompt_exposure_allowed is False
    assert server.durable_ingestion_allowed is False
    assert server.to_transport_config(headers={})["transport"] == "streamable_http"


def test_auth_readiness_checks_env_without_leaking_secret(test_env, monkeypatch):
    _ = test_env
    server = RegisteredMCPServer(
        server_id="remote_docs",
        transport="remote_http",
        protocol_version="2025-11-25",
        url="https://example.com/mcp",
        auth_mode="env",
        auth_token_env="REMOTE_DOCS_TOKEN",
    )
    ready, source = auth_readiness(server)
    assert ready is False
    assert source == "missing_env:REMOTE_DOCS_TOKEN"

    monkeypatch.setenv("REMOTE_DOCS_TOKEN", "super-secret")
    ready, source = auth_readiness(server)
    assert ready is True
    assert source == "env:REMOTE_DOCS_TOKEN"


def test_remote_probe_reports_transport_errors(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "remote_docs",
            "transport": "remote_http",
            "url": "https://example.com/mcp",
            "enabled": True,
        }
    ]
    client = MCPClient(configured)
    monkeypatch.setattr(
        "brain.adapters.mcp.transports.StreamableHTTPMCPTransport.list_tools",
        lambda self: (_ for _ in ()).throw(RuntimeError("MCP_HTTP_FAILED:dns lookup failed")),
    )

    ok, reason = client.probe_server(server="remote_docs")

    assert ok is False
    assert reason == "MCP_HTTP_FAILED:dns lookup failed"


def test_terminal_callbacks_intercept_mcp_approval_and_cache_session_decision(
    test_env, monkeypatch
):
    _ = test_env
    configured = migrated_settings()
    approval_store = ApprovalStore(configured.paths.db_path)
    monkeypatch.setattr(
        "brain.mcp.service.MCPService.explain",
        lambda self, **kwargs: {
            "policy": {"reason": "confirmation_required"},
            "safety": {"external_side_effects": True, "destructive": False},
            "description": "Delete an external note",
        },
    )
    monkeypatch.setattr("brain.mcp.approvals.prompt_text", lambda **kwargs: "m")
    callbacks = TerminalCallbacks(
        console=Console(record=True),
        settings=configured,
        approval_store=approval_store,
    )
    callbacks.on_turn_start("chat_mcp_governed_workflows", 1)

    approved = callbacks.on_write_confirm(
        "mcp_call_tool",
        {"server": "demo", "tool": "delete_note", "arguments": {"id": "1"}},
    )

    assert approved is True
    rows = approval_store.list_subject("chat_mcp_governed_workflows")
    assert any("mcp:session:demo:delete_note:allow" == row["gate_id"] for row in rows)


def test_capability_router_narrows_by_travel_intent():
    router = MCPCapabilityRouter()
    capabilities = [
        CanonicalCapability(
            provider="travel",
            server_id="travel",
            name="search_flights",
            kind=CapabilityKind.TOOL,
            description="Search flights",
            tags=("travel",),
        ),
        CanonicalCapability(
            provider="travel",
            server_id="travel",
            name="search_hotels",
            kind=CapabilityKind.TOOL,
            description="Search hotels",
            tags=("travel",),
        ),
        CanonicalCapability(
            provider="ops",
            server_id="ops",
            name="create_incident",
            kind=CapabilityKind.TOOL,
            description="Create incident",
            tags=("ops",),
            safety=SafetyMeta(read_only=False, requires_confirmation=True),
        ),
    ]

    exposure = router.expose(
        capabilities=capabilities,
        intent="find flights to delhi and hotel options",
        agent_profile="travel",
        enabled_tool_sets=("travel",),
        limit=2,
    )

    assert [item.name for item in exposure.selected] == ["search_flights", "search_hotels"]
    assert any(item["name"] == "create_incident" for item in exposure.excluded)


def test_health_monitor_enters_cooldown_after_repeated_failures():
    monitor = MCPHealthMonitor()
    server = RegisteredMCPServer(
        server_id="remote_ops",
        transport="remote_http",
        protocol_version="2025-11-25",
        url="https://example.com/mcp",
        failure_threshold=2,
        cooldown_seconds=30,
    )
    monitor.record_failure(server, error="timeout")
    allowed, _ = monitor.can_execute(server)
    assert allowed is True
    monitor.record_failure(server, error="timeout")
    allowed, reason = monitor.can_execute(server)
    assert allowed is False
    assert reason.startswith("server_cooldown_active:")


def test_compile_resource_builds_artifact_and_logs_event(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "docs",
            "transport": "remote_http",
            "url": "https://example.com/mcp",
            "enabled": True,
        }
    ]
    log = event_log(configured)
    service = mcp_service(
        configured,
        event_log=log,
        vector_store=_FakeVectorStore(),
        file_hash_store=_FakeFileHashStore(),
    )
    monkeypatch.setattr(
        service.executor,
        "read_resource",
        lambda **kwargs: type(
            "_Exec",
            (),
            {
                "success": True,
                "output": {"contents": [{"type": "text", "text": "design doc"}]},
                "trace_id": "mcp_trace_compile",
            },
        )(),
    )

    artifact = service.compile_resource(server_id="docs", resource_name="mcp://docs/design")

    assert hasattr(artifact, "to_dict")
    payload = artifact.to_dict()
    assert payload["server_id"] == "docs"
    assert Path(payload["stored_path"]).exists()
    events = log.list_events(event_type="mcp.resource.compiled", limit=5)
    assert events


def test_end_to_end_registry_discovery_exposure_approval_execution_trace(test_env, monkeypatch):
    _ = test_env
    configured = settings()
    configured.control_plane.mcp_servers = [
        {
            "name": "remote_notes",
            "transport": "remote_http",
            "url": "https://example.com/mcp",
            "enabled": True,
            "allowed_tools": ["list_*", "delete_*"],
            "require_approval": ["delete_*"],
            "tags": ["notes", "research"],
        }
    ]
    log = event_log(configured)
    service = mcp_service(configured, event_log=log)
    monkeypatch.setattr(
        service.discovery.client,
        "list_tools",
        lambda server=None: {
            "remote_notes": [
                MCPTool(
                    name="list_notes", description="List notes", annotations={"readOnlyHint": True}
                ),
                MCPTool(
                    name="delete_note",
                    description="Delete note",
                    annotations={"destructiveHint": True},
                ),
            ]
        },
    )
    monkeypatch.setattr(
        service.discovery.client, "list_resources", lambda server=None: {"remote_notes": []}
    )
    monkeypatch.setattr(
        service.discovery.client, "list_prompts", lambda server=None: {"remote_notes": []}
    )
    monkeypatch.setattr("brain.mcp.approvals.prompt_text", lambda **kwargs: "y")
    monkeypatch.setattr(
        service.executor.client,
        "call_tool",
        lambda **kwargs: MCPCallResult(ok=True, output={"deleted": True}),
    )

    exposure = service.expose_capabilities(
        intent="delete the duplicate note",
        agent_profile="research",
        server_id="remote_notes",
        limit=5,
        refresh=True,
        session_id="chat_mcp_governed_flow",
    )
    assert any(item.name == "delete_note" for item in exposure.selected)

    manager = MCPApprovalManager(
        service=service, approval_store=ApprovalStore(configured.paths.db_path)
    )
    request = manager.build_request(
        session_id="chat_mcp_governed_flow",
        server_id="remote_notes",
        capability_name="delete_note",
        arguments={"id": "n1"},
    )
    resolution = manager.prompt_and_record(Console(record=True), request)
    assert resolution.approved is True

    result = service.call_tool(
        server_id="remote_notes",
        capability_name="delete_note",
        arguments={"id": "n1"},
        confirm=True,
        session_id="chat_mcp_governed_flow",
    )
    assert result["success"] is True

    events = log.list_events(limit=20)
    event_types = {row["event_type"] for row in events}
    assert "mcp.exposure.computed" in event_types
    assert "mcp.approval.resolved" in event_types
    assert "mcp.tool.called" in event_types


def test_cli_governed_workflow_commands(test_env, monkeypatch):
    _ = test_env

    class _Artifact:
        def to_dict(self):
            return {
                "server_id": "demo",
                "resource_uri": "mcp://demo/doc",
                "stored_path": "/tmp/demo.md",
            }

    class _FakeService:
        def warmup(self, *, refresh=True):
            _ = refresh
            return {
                "ok": True,
                "servers": [{"server_id": "demo", "capability_count": 2, "errors": []}],
            }

        def explain(self, **kwargs):
            _ = kwargs
            return {"server_id": "demo", "name": "list_notes", "policy": {"reason": "allowed"}}

        def compile_resource(self, **kwargs):
            _ = kwargs
            return _Artifact()

        def list_approvals(self, *, session_id: str | None = None):
            return [
                {
                    "gate_id": "mcp:capability:demo:list_notes:allow",
                    "decision": "approved",
                    "created_at": "now",
                    "session_id": session_id,
                }
            ]

        def discover(self, **kwargs):
            _ = kwargs
            return []

        def expose_capabilities(self, **kwargs):
            _ = kwargs
            return type("_Exposure", (), {"selected": (), "excluded": ()})()

        def list_servers(self):
            return []

        def doctor(self, *, deep=False):
            _ = deep
            return {"ok": True, "servers": []}

        def call_tool(self, **kwargs):
            _ = kwargs
            return {"success": True, "output": {"ok": True}}

        def read_resource(self, **kwargs):
            _ = kwargs
            return type("_Read", (), {"to_dict": lambda self: {"payload": {"ok": True}}})()

    monkeypatch.setattr("brain.cli.mcp.get_mcp_service", lambda: _FakeService())

    warmup = runner.invoke(app, ["mcp", "warmup", "--json"])
    assert warmup.exit_code == 0
    assert '"ok": true' in warmup.stdout.lower()

    explain = runner.invoke(app, ["mcp", "explain", "demo", "list_notes", "--json"])
    assert explain.exit_code == 0
    assert '"server_id": "demo"' in explain.stdout

    approvals = runner.invoke(
        app,
        ["mcp", "approvals", "list", "--session-id", "chat_mcp_governed_workflows", "--json"],
    )
    assert approvals.exit_code == 0
    assert '"decision": "approved"' in approvals.stdout

    compiled = runner.invoke(app, ["mcp", "compile-resource", "demo", "mcp://demo/doc", "--json"])
    assert compiled.exit_code == 0
    assert '"stored_path": "/tmp/demo.md"' in compiled.stdout
