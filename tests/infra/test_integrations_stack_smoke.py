from __future__ import annotations
import pytest

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _json(stdout: str) -> dict:
    return json.loads(stdout.strip())


def test_repo_boots_with_all_integrations_disabled(test_env, monkeypatch):
    _ = test_env
    monkeypatch.delenv("SB_N8N_ENABLED", raising=False)
    monkeypatch.delenv("SB_DIFY_ENABLED", raising=False)

    from brain.kernel import get_default_registry

    registry = get_default_registry()
    ids = set(registry.list_ids())
    assert not any(tool_id.startswith("n8n.") for tool_id in ids)
    assert not any(tool_id.startswith("dify.") for tool_id in ids)


def test_ollama_only_mode_reports_active_embedding_backend(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_OLLAMA_EMBED_MODEL", "nomic-embed-text")
    monkeypatch.setenv("SB_OLLAMA_HOST", "http://localhost:11434")

    fake_ollama = SimpleNamespace(
        Client=lambda **kwargs: SimpleNamespace(
            list=lambda: SimpleNamespace(models=[SimpleNamespace(model="nomic-embed-text")])
        )
    )

    with patch.dict("sys.modules", {"ollama": fake_ollama}):
        result = runner.invoke(app, ["ollama", "status", "--json"])

    assert result.exit_code == 0
    payload = _json(result.stdout)
    assert payload["active_embedding_backend"] == "OllamaEmbeddingBackend"
    assert payload["embedding_model"] == "nomic-embed-text"


def test_n8n_enabled_but_unreachable_fails_gracefully(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    with patch(
        "brain.integrations.n8n.registry_bridge._resolve_transport",
        return_value={
            "mode": "http",
            "reachable": False,
            "fallback_reason": "",
            "mcp_server_id": "",
            "mcp_registered": False,
            "mcp_healthy": False,
            "http_ready": True,
        },
    ):
        result = runner.invoke(app, ["n8n", "status", "--json"])

    assert result.exit_code == 1
    payload = _json(result.stdout)
    assert payload["health_reachable"] is False
    assert "Check SB_N8N_BASE_URL" in payload["message"]


def test_dify_enabled_but_unreachable_fails_gracefully(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_DIFY_ENABLED", "true")
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")

    with patch(
        "brain.integrations.dify.registry_bridge.DifyClient.health_check",
        return_value=False,
    ):
        result = runner.invoke(app, ["dify", "status", "--json"])

    assert result.exit_code == 1
    payload = _json(result.stdout)
    assert payload["health_reachable"] is False
    assert "SB_DIFY_BASE_URL" in payload["message"]


def test_side_effectful_n8n_workflow_requests_approval(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.kernel import RunBudget, RunContext, ToolExecutor, ToolPolicy, ToolRegistry

    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry, client=MagicMock())
    bridge.register_all()

    ctx = RunContext.create(session_id="approval_smoke", budget=RunBudget(max_tool_calls=5))
    result = ToolExecutor(registry, ToolPolicy.normal()).execute(
        ctx,
        "n8n.send_summary",
        {"inputs": {"recipient": "ops@example.com", "summary": "hello"}},
    )

    assert result.success is False
    assert "Approval required" in result.error_message


def test_read_only_n8n_workflow_does_not_require_approval(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.integrations.n8n.contracts import N8nResult
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.kernel import RunBudget, RunContext, ToolExecutor, ToolPolicy, ToolRegistry

    mock_client = MagicMock()
    mock_client.invoke_workflow.return_value = N8nResult(
        workflow_id="webhook_ping",
        success=True,
        output={"ok": True},
        execution_id="exec-1",
    )

    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry, client=mock_client)
    bridge.register_all()

    ctx = RunContext.create(session_id="readonly_smoke", budget=RunBudget(max_tool_calls=5))
    result = ToolExecutor(registry, ToolPolicy.normal()).execute(
        ctx,
        "n8n.webhook_ping",
        {"inputs": {"message": "ping"}, "session_id": ctx.session_id, "trace_id": ctx.trace_id},
    )

    assert result.success is True


def test_dify_result_normalization_is_stable(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")

    from brain.integrations.dify.client import DifyClient
    from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType

    client = DifyClient()
    with patch.object(
        client,
        "_request_with_retry",
        return_value={
            "task_id": "task-1",
            "data": {
                "status": "succeeded",
                "outputs": {"summary": "Done", "raw": {"opaque": object()}, "items": ["a", 1]},
            },
        },
    ):
        result = client.invoke_workflow(
            DifyAppSpec(
                app_id="doc_extract",
                app_name="Doc Extract",
                description="desc",
                app_type=DifyAppType.WORKFLOW,
            ),
            inputs={"doc": "hello"},
        )

    assert result.success is True
    assert result.outputs == {"summary": "Done", "raw": {}, "items": ["a", 1]}


def test_event_logging_fires_on_every_integration_call(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")
    monkeypatch.setenv("SB_DIFY_ENABLED", "true")
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    # The integration-hardening pass tightened _has_config_for_app: non-default
    # Dify app_ids require app-scoped credentials. ``qa_assistant`` is the
    # registered starter app exercised below; without scoped env vars the
    # tool reports UNAVAILABLE before the mock client is ever invoked.
    monkeypatch.setenv("SB_DIFY_APP_QA_ASSISTANT_API_KEY", "app-key")
    monkeypatch.setenv("SB_DIFY_APP_QA_ASSISTANT_BASE_URL", "http://localhost/v1")

    from brain.cli._factory import get_event_log
    from brain.integrations.dify.contracts import DifyResult
    from brain.integrations.dify.registry_bridge import DifyRegistryBridge
    from brain.integrations.n8n.contracts import N8nResult
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.kernel import RunBudget, RunContext, ToolExecutor, ToolPolicy, ToolRegistry

    event_log = get_event_log()
    registry = ToolRegistry()
    N8nRegistryBridge(
        registry,
        event_log=event_log,
        client=MagicMock(
            invoke_workflow=MagicMock(
                return_value=N8nResult(
                    workflow_id="webhook_ping", success=True, output={"ok": True}, execution_id="e1"
                )
            )
        ),
    ).register_all()
    DifyRegistryBridge(
        registry,
        event_log=event_log,
        client=MagicMock(
            invoke=MagicMock(
                return_value=DifyResult(app_id="qa_assistant", success=True, answer="ok")
            )
        ),
    ).register_all()

    executor = ToolExecutor(registry, ToolPolicy.normal(), event_log=event_log)
    n8n_ctx = RunContext.create(session_id="event_n8n", budget=RunBudget(max_tool_calls=5))
    dify_ctx = RunContext.create(session_id="event_dify", budget=RunBudget(max_tool_calls=5))
    assert executor.execute(
        n8n_ctx,
        "n8n.webhook_ping",
        {"inputs": {}, "session_id": n8n_ctx.session_id, "trace_id": n8n_ctx.trace_id},
    ).success
    assert executor.execute(
        dify_ctx,
        "dify.qa_assistant",
        {"query": "hello", "session_id": dify_ctx.session_id, "trace_id": dify_ctx.trace_id},
    ).success

    n8n_rows = event_log.list_tool_calls(
        tool_name="n8n.webhook_ping", session_id="event_n8n", limit=5
    )
    dify_rows = event_log.list_tool_calls(
        tool_name="dify.qa_assistant", session_id="event_dify", limit=5
    )
    assert n8n_rows and dify_rows
    assert json.loads(str(n8n_rows[0]["metadata_json"]))["trace_id"] == n8n_ctx.trace_id
    assert json.loads(str(dify_rows[0]["metadata_json"]))["trace_id"] == dify_ctx.trace_id


def test_inbound_allowlist_blocks_non_approved_exposure(test_env, monkeypatch):
    _ = test_env
    monkeypatch.delenv("SB_N8N_INBOUND_ALLOWED_TOOLS", raising=False)
    from brain.kernel.contracts import SafetyClass, ToolSpec
    from brain.kernel.tooling.registry import ToolRegistry
    from brain.serve import create_serve_app

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            tool_id="read_file",
            name="Read File",
            description="Read a file",
            safety_class=SafetyClass.READ_ONLY,
        ),
        lambda path: {"path": path, "content": "hello"},
    )
    monkeypatch.setattr("brain.serve.routers.n8n.get_default_registry", lambda: registry)

    app_instance = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app_instance)
    blocked = client.post(
        "/integrations/n8n/tools/read_file/invoke",
        headers={"Authorization": "Bearer test-token"},
        json={"args": {"path": "note.md"}},
    )
    assert blocked.status_code == 403


def test_mcp_fallback_to_http_works_as_intended(test_env, monkeypatch):
    _ = test_env
    monkeypatch.setenv("SB_N8N_ENABLED", "true")
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")
    monkeypatch.setenv("SB_N8N_MCP_SERVER_ID", "n8n-mcp")

    from brain.integrations.n8n.contracts import N8nWorkflowSpec, SideEffectLevel
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.kernel.tooling.registry import ToolRegistry

    mock_client = MagicMock()
    mock_client.invoke_workflow.return_value = SimpleNamespace(
        success=True,
        to_tool_data=lambda: {"workflow_id": "wf"},
    )
    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry, client=mock_client)
    spec = N8nWorkflowSpec(
        workflow_id="wf",
        workflow_name="WF",
        description="desc",
        webhook_path="/webhook/wf",
        side_effect_level=SideEffectLevel.READ_ONLY,
    )
    bridge.register_workflow(spec)

    with patch(
        "brain.integrations.n8n.registry_bridge._resolve_transport",
        return_value={
            "mode": "http",
            "reachable": True,
            "fallback_reason": "mcp unhealthy",
            "mcp_server_id": "n8n-mcp",
            "mcp_registered": True,
            "mcp_healthy": False,
            "http_ready": True,
        },
    ):
        payload = registry.get_callable(spec.tool_id)(inputs={"x": 1})

    assert payload["workflow_id"] == "wf"
    mock_client.invoke_workflow.assert_called_once()
