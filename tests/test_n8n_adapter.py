"""Tests for the n8n integration adapter."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------


def test_workflow_spec_tool_id():
    from brain.integrations.n8n.contracts import N8nWorkflowSpec, SideEffectLevel

    spec = N8nWorkflowSpec(
        workflow_id="send-email-123",
        workflow_name="Send Email",
        description="Send email",
        webhook_path="/webhook/abc",
        side_effect_level=SideEffectLevel.SIDE_EFFECTFUL,
    )
    assert spec.tool_id == "n8n.send_email_123"


def test_n8n_result_to_tool_data():
    from brain.integrations.n8n.contracts import N8nResult

    r = N8nResult(
        workflow_id="wf1",
        success=True,
        output={"summary": "done"},
        execution_id="exec-42",
    )
    data = r.to_tool_data()
    assert data["workflow_id"] == "wf1"
    assert data["execution_id"] == "exec-42"
    assert data["output"] == {"summary": "done"}


# ---------------------------------------------------------------------------
# Client — config validation
# ---------------------------------------------------------------------------


def test_client_requires_base_url(monkeypatch):
    monkeypatch.delenv("SB_N8N_BASE_URL", raising=False)
    monkeypatch.delenv("SB_N8N_API_KEY", raising=False)
    from brain.integrations.n8n.client import N8nClient, N8nConfigError

    client = N8nClient()
    with pytest.raises(N8nConfigError, match="SB_N8N_BASE_URL"):
        client._require_config()


def test_client_requires_api_key(monkeypatch):
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.delenv("SB_N8N_API_KEY", raising=False)
    from brain.integrations.n8n.client import N8nClient, N8nConfigError

    client = N8nClient()
    with pytest.raises(N8nConfigError, match="SB_N8N_API_KEY"):
        client._require_config()


def test_client_reads_env(monkeypatch):
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://n8n:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key123")
    monkeypatch.setenv("SB_N8N_TIMEOUT_SECONDS", "45")
    from brain.integrations.n8n.client import N8nClient

    c = N8nClient()
    assert c.base_url == "http://n8n:5678"
    assert c._api_key == "key123"
    assert c.timeout_s == 45


# ---------------------------------------------------------------------------
# Client — invocation
# ---------------------------------------------------------------------------


def _make_spec(workflow_id="wf1", webhook_path="/webhook/abc"):
    from brain.integrations.n8n.contracts import N8nWorkflowSpec, SideEffectLevel

    return N8nWorkflowSpec(
        workflow_id=workflow_id,
        workflow_name="Test WF",
        description="desc",
        webhook_path=webhook_path,
        side_effect_level=SideEffectLevel.SIDE_EFFECTFUL,
    )


def test_invoke_workflow_success(monkeypatch):
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")
    from brain.integrations.n8n.client import N8nClient

    client = N8nClient()
    spec = _make_spec()
    response_data = {"executionId": "exec-99", "data": {"result": "ok"}}

    with patch.object(client, "_request", return_value=response_data):
        result = client.invoke_workflow(spec, {"key": "val"})

    assert result.success is True
    assert result.execution_id == "exec-99"
    assert result.output == response_data


def test_invoke_workflow_failure(monkeypatch):
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")
    from brain.integrations.n8n.client import N8nClient

    client = N8nClient()
    spec = _make_spec()

    with patch.object(client, "_request", side_effect=RuntimeError("conn refused")):
        result = client.invoke_workflow(spec, {})

    assert result.success is False
    assert "conn refused" in result.error_message


def test_invoke_workflow_retries_transient_error_then_succeeds(monkeypatch):
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")
    from brain.integrations.n8n.client import N8nClient

    client = N8nClient()
    spec = _make_spec()

    with (
        patch.object(
            client,
            "_request",
            side_effect=[
                RuntimeError("n8n unreachable at http://localhost:5678/webhook/abc: refused"),
                {"executionId": "exec-100", "data": {"result": "ok"}},
            ],
        ),
        patch("brain.integrations.n8n.client.time.sleep") as sleep_mock,
    ):
        result = client.invoke_workflow(spec, {"key": "val"})

    assert result.success is True
    assert result.execution_id == "exec-100"
    assert result.retries == 1
    sleep_mock.assert_called_once()


def test_health_check_true(monkeypatch):
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")
    from brain.integrations.n8n.client import N8nClient

    client = N8nClient()
    with patch.object(client, "_request", return_value={"data": []}):
        assert client.health_check() is True


def test_health_check_false_on_error(monkeypatch):
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")
    from brain.integrations.n8n.client import N8nClient

    client = N8nClient()
    with patch.object(client, "_request", side_effect=RuntimeError("unreachable")):
        assert client.health_check() is False


def test_auth_failure_raises(monkeypatch):
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "wrong")
    from brain.integrations.n8n.client import N8nClient

    client = N8nClient()
    with patch.object(client, "_request", side_effect=RuntimeError("HTTP 401")):
        result = client.invoke_workflow(_make_spec(), {})
    assert result.success is False
    assert "401" in result.error_message


# ---------------------------------------------------------------------------
# Registry bridge
# ---------------------------------------------------------------------------


def test_registry_bridge_registers_tool(monkeypatch):
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.integrations.n8n.contracts import N8nWorkflowSpec, SideEffectLevel

    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry)
    spec = N8nWorkflowSpec(
        workflow_id="my-flow",
        workflow_name="My Flow",
        description="desc",
        webhook_path="/webhook/my-flow",
        side_effect_level=SideEffectLevel.EXTERNAL_FETCH,
    )
    bridge.register_workflow(spec)
    assert "n8n.my_flow" in registry._specs
    from brain.kernel.contracts import SafetyClass

    assert registry._specs["n8n.my_flow"].safety_class == SafetyClass.NETWORK


def test_registry_bridge_destructive_maps_to_destructive(monkeypatch):
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.integrations.n8n.contracts import N8nWorkflowSpec, SideEffectLevel
    from brain.kernel.contracts import SafetyClass

    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry)
    spec = N8nWorkflowSpec(
        workflow_id="delete-records",
        workflow_name="Delete Records",
        description="desc",
        webhook_path="/webhook/del",
        side_effect_level=SideEffectLevel.DESTRUCTIVE,
    )
    bridge.register_workflow(spec)
    assert registry._specs["n8n.delete_records"].safety_class == SafetyClass.DESTRUCTIVE


def test_registry_bridge_requires_approval_overrides_network(monkeypatch):
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.integrations.n8n.contracts import N8nWorkflowSpec, SideEffectLevel
    from brain.kernel.contracts import SafetyClass

    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry)
    spec = N8nWorkflowSpec(
        workflow_id="fetch-but-gated",
        workflow_name="Fetch But Gated",
        description="desc",
        webhook_path="/webhook/fetch",
        side_effect_level=SideEffectLevel.EXTERNAL_FETCH,
        requires_approval=True,
    )
    bridge.register_workflow(spec)
    assert registry._specs["n8n.fetch_but_gated"].safety_class == SafetyClass.DESTRUCTIVE


def test_registry_bridge_callable_invokes_client(monkeypatch):
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.integrations.n8n.contracts import N8nWorkflowSpec, N8nResult, SideEffectLevel
    from brain.integrations.n8n.client import N8nClient

    registry = ToolRegistry()
    mock_client = MagicMock(spec=N8nClient)
    mock_client.invoke_workflow.return_value = N8nResult(
        workflow_id="wf1", success=True, output={"ok": 1}, execution_id="e1"
    )
    bridge = N8nRegistryBridge(registry, client=mock_client)
    spec = N8nWorkflowSpec(
        workflow_id="wf1",
        workflow_name="WF1",
        description="desc",
        webhook_path="/webhook/wf1",
        side_effect_level=SideEffectLevel.READ_ONLY,
    )
    bridge.register_workflow(spec)

    fn = registry._callables["n8n.wf1"]
    data = fn(inputs={"x": 1})
    assert data["workflow_id"] == "wf1"
    mock_client.invoke_workflow.assert_called_once()


def test_register_all_registers_starter_workflows(monkeypatch):
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge, starter_workflow_specs
    from brain.kernel.tooling.registry import ToolRegistry

    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry)
    bridge.register_all()

    starter_ids = {spec.tool_id for spec in starter_workflow_specs()}
    assert starter_ids.issubset(set(registry.list_ids()))
    send_summary = registry.get("n8n.send_summary")
    assert send_summary is not None
    assert send_summary.metadata["adapter_kind"] == "n8n"
    assert send_summary.metadata["approval_required"] is True
    assert send_summary.metadata["input_schema"]["type"] == "object"


def test_n8n_inbound_allowlist_defaults_to_deny(monkeypatch):
    monkeypatch.delenv("SB_N8N_INBOUND_ALLOWED_TOOLS", raising=False)
    from brain.integrations.n8n.registry_bridge import (
        is_tool_exposed_to_n8n,
        n8n_inbound_allowed_tools,
    )

    assert n8n_inbound_allowed_tools() == ()
    assert is_tool_exposed_to_n8n("read_file") is False


def test_n8n_inbound_allowlist_enforces_patterns(monkeypatch):
    monkeypatch.setenv("SB_N8N_INBOUND_ALLOWED_TOOLS", "read_*,vault.search")
    from brain.integrations.n8n.registry_bridge import is_tool_exposed_to_n8n

    assert is_tool_exposed_to_n8n("read_file") is True
    assert is_tool_exposed_to_n8n("vault.search") is True
    assert is_tool_exposed_to_n8n("write_file") is False


def test_n8n_status_snapshot_reports_http_fallback(monkeypatch):
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")
    monkeypatch.setenv("SB_N8N_MCP_SERVER_ID", "n8n-mcp")

    from brain.integrations.n8n.registry_bridge import n8n_status_snapshot

    with patch(
        "brain.integrations.n8n.registry_bridge._resolve_transport",
        return_value={
            "mode": "http",
            "reachable": True,
            "fallback_reason": "MCP probe failed",
            "mcp_server_id": "n8n-mcp",
            "mcp_registered": True,
            "mcp_healthy": False,
            "http_ready": True,
        },
    ):
        payload = n8n_status_snapshot()

    assert payload["mode"] == "http"
    assert payload["health_reachable"] is True
    assert "HTTP fallback" in payload["message"]


def test_n8n_tool_executor_logs_event_metadata(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.cli._factory import get_event_log
    from brain.integrations.n8n.contracts import N8nResult
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.kernel import RunBudget, RunContext, ToolExecutor, ToolPolicy, ToolRegistry

    mock_client = MagicMock()
    mock_client.invoke_workflow.return_value = N8nResult(
        workflow_id="webhook_ping",
        success=True,
        output={"ok": True},
        execution_id="exec-1",
        retries=1,
        transport_mode="http",
    )

    event_log = get_event_log()
    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry, event_log=event_log, client=mock_client)
    bridge.register_all()

    ctx = RunContext.create(
        agent_name="test-agent",
        session_id="n8n_executor_smoke",
        budget=RunBudget(max_tool_calls=5),
    )
    result = ToolExecutor(registry, ToolPolicy.normal(), event_log=event_log).execute(
        ctx,
        "n8n.webhook_ping",
        {"inputs": {"message": "ping"}, "session_id": ctx.session_id, "trace_id": ctx.trace_id},
    )

    assert result.success is True
    rows = event_log.list_tool_calls(
        tool_name="n8n.webhook_ping", session_id=ctx.session_id, limit=5
    )
    assert rows
    metadata = json.loads(str(rows[0].get("metadata_json") or "{}"))
    assert metadata["adapter_kind"] == "n8n"
    assert metadata["result_status"] == "success"


def test_registry_bridge_callable_raises_on_failure(monkeypatch):
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.integrations.n8n.contracts import N8nWorkflowSpec, N8nResult, SideEffectLevel
    from brain.integrations.n8n.client import N8nClient

    registry = ToolRegistry()
    mock_client = MagicMock(spec=N8nClient)
    mock_client.invoke_workflow.return_value = N8nResult(
        workflow_id="wf1", success=False, error_message="timeout"
    )
    bridge = N8nRegistryBridge(registry, client=mock_client)
    spec = N8nWorkflowSpec(
        workflow_id="wf1",
        workflow_name="WF1",
        description="desc",
        webhook_path="/webhook/wf1",
        side_effect_level=SideEffectLevel.READ_ONLY,
    )
    bridge.register_workflow(spec)

    fn = registry._callables["n8n.wf1"]
    with pytest.raises(RuntimeError, match="timeout"):
        fn()


# ---------------------------------------------------------------------------
# Redaction helper
# ---------------------------------------------------------------------------


def test_redact_hides_api_key():
    from brain.integrations.n8n.client import _redact

    d = {"api_key": "secret", "payload": {"data": 1}}
    result = _redact(d)
    assert result["api_key"] == "***REDACTED***"
    assert result["payload"]["data"] == 1


def test_redact_case_insensitive():
    from brain.integrations.n8n.client import _redact

    assert _redact({"ApiKey": "secret"})["ApiKey"] == "***REDACTED***"
    assert _redact({"TOKEN": "secret"})["TOKEN"] == "***REDACTED***"
