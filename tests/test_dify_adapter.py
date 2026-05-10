"""Tests for the Dify integration adapter."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------


def test_app_spec_tool_id():
    from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType

    spec = DifyAppSpec(
        app_id="doc-extractor-v2",
        app_name="Doc Extractor",
        description="Extract data",
        app_type=DifyAppType.WORKFLOW,
    )
    assert spec.tool_id == "dify.doc_extractor_v2"


def test_dify_result_to_tool_data():
    from brain.integrations.dify.contracts import DifyResult

    r = DifyResult(
        app_id="app1",
        success=True,
        answer="The answer is 42.",
        outputs={"key": "val"},
        conversation_id="conv-1",
        message_id="msg-1",
    )
    data = r.to_tool_data()
    assert data["answer"] == "The answer is 42."
    assert data["conversation_id"] == "conv-1"
    assert data["outputs"]["key"] == "val"


# ---------------------------------------------------------------------------
# Client — config validation
# ---------------------------------------------------------------------------


def test_client_requires_base_url(monkeypatch):
    monkeypatch.delenv("SB_DIFY_BASE_URL", raising=False)
    monkeypatch.delenv("SB_DIFY_API_KEY", raising=False)
    from brain.integrations.dify.client import DifyClient, DifyConfigError

    client = DifyClient()
    with pytest.raises(DifyConfigError, match="SB_DIFY_BASE_URL"):
        client._require_config()


def test_client_requires_api_key(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.delenv("SB_DIFY_API_KEY", raising=False)
    from brain.integrations.dify.client import DifyClient, DifyConfigError

    client = DifyClient()
    with pytest.raises(DifyConfigError, match="SB_DIFY_API_KEY"):
        client._require_config()


def test_client_reads_env(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://dify/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-abc")
    monkeypatch.setenv("SB_DIFY_TIMEOUT", "90")
    from brain.integrations.dify.client import DifyClient

    c = DifyClient()
    assert c.base_url == "http://dify/v1"
    assert c._api_key == "app-abc"
    assert c.timeout_s == 90


def test_named_app_requires_scoped_api_key(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "global-key")
    monkeypatch.delenv("SB_DIFY_APP_BILLING_BOT_API_KEY", raising=False)
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    result = client.invoke_chat(_make_chat_spec("billing-bot"), query="hello")

    assert result.success is False
    assert "SB_DIFY_APP_BILLING_BOT_API_KEY" in result.error_message


def test_named_app_resolves_scoped_env(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "global-key")
    monkeypatch.setenv("SB_DIFY_APP_DOC_EXTRACTOR_V2_API_KEY", "scoped-key")
    monkeypatch.setenv("SB_DIFY_APP_DOC_EXTRACTOR_V2_BASE_URL", "http://dify.internal/v1")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    base_url, api_key = client._resolve_config(_make_chat_spec("doc-extractor-v2"))

    assert base_url == "http://dify.internal/v1"
    assert api_key == "scoped-key"


# ---------------------------------------------------------------------------
# Client — invocation
# ---------------------------------------------------------------------------


def _make_chat_spec(app_id="chat1"):
    from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType

    return DifyAppSpec(
        app_id=app_id,
        app_name="Chat App",
        description="desc",
        app_type=DifyAppType.CHAT,
    )


def _make_workflow_spec(app_id="wf1"):
    from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType

    return DifyAppSpec(
        app_id=app_id,
        app_name="Workflow App",
        description="desc",
        app_type=DifyAppType.WORKFLOW,
    )


def test_invoke_chat_success(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    response = {
        "answer": "Paris is the capital.",
        "id": "msg-123",
        "conversation_id": "conv-456",
    }
    with patch.object(client, "_request_with_retry", return_value=response):
        result = client.invoke_chat(_make_chat_spec(), query="What is the capital of France?")

    assert result.success is True
    assert result.answer == "Paris is the capital."
    assert result.message_id == "msg-123"
    assert result.conversation_id == "conv-456"


def test_invoke_workflow_success(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    response = {
        "task_id": "task-1",
        "data": {"status": "succeeded", "outputs": {"summary": "Done."}},
    }
    with patch.object(client, "_request_with_retry", return_value=response):
        result = client.invoke_workflow(_make_workflow_spec(), inputs={"doc": "content"})

    assert result.success is True
    assert result.outputs["summary"] == "Done."


def test_invoke_chat_normalizes_usage(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    response = {
        "answer": "Normalized answer",
        "id": "msg-1",
        "conversation_id": "conv-1",
        "metadata": {"usage": {"prompt_tokens": 10, "total_tokens": 15, "raw_vendor": "ignore"}},
        "debug": {"opaque": True},
    }
    with patch.object(client, "_request_with_retry", return_value=response):
        result = client.invoke_chat(_make_chat_spec(), query="hello")

    assert result.success is True
    assert result.answer == "Normalized answer"
    assert result.outputs == {}
    assert result.usage == {"prompt_tokens": 10, "total_tokens": 15}


def test_invoke_workflow_filters_raw_nested_outputs(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    response = {
        "task_id": "task-1",
        "data": {
            "status": "succeeded",
            "outputs": {
                "summary": "Done.",
                "raw": {"opaque": object()},
                "items": ["a", {"skip": True}, 5],
            },
        },
    }
    with patch.object(client, "_request_with_retry", return_value=response):
        result = client.invoke_workflow(_make_workflow_spec(), inputs={"doc": "content"})

    assert result.success is True
    assert result.outputs["summary"] == "Done."
    assert result.outputs["items"] == ["a", 5]
    assert result.outputs["raw"] == {}


def test_invoke_returns_failure_on_error(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    with patch.object(client, "_request_with_retry", side_effect=RuntimeError("timeout")):
        result = client.invoke_chat(_make_chat_spec(), query="q")

    assert result.success is False
    assert "timeout" in result.error_message


def test_health_check_true(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    with patch.object(client, "_request", return_value={"name": "MyApp"}):
        assert client.health_check() is True


def test_health_check_false_on_error(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    with patch.object(client, "_request", side_effect=RuntimeError("HTTP 401")):
        assert client.health_check() is False


# ---------------------------------------------------------------------------
# Registry bridge
# ---------------------------------------------------------------------------


def test_dify_bridge_registers_tool(monkeypatch):
    monkeypatch.setenv("SB_DIFY_ENABLED", "true")
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.dify.registry_bridge import DifyRegistryBridge

    registry = ToolRegistry()
    bridge = DifyRegistryBridge(registry)
    bridge.register_app(_make_chat_spec("myapp"))
    assert "dify.myapp" in registry._specs


def test_dify_bridge_named_app_available_with_scoped_key(monkeypatch):
    monkeypatch.setenv("SB_DIFY_ENABLED", "true")
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.delenv("SB_DIFY_API_KEY", raising=False)
    monkeypatch.setenv("SB_DIFY_APP_DOC_EXTRACTOR_V2_API_KEY", "app-key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.dify.registry_bridge import DifyRegistryBridge

    registry = ToolRegistry()
    bridge = DifyRegistryBridge(registry)
    bridge.register_app(_make_chat_spec("doc-extractor-v2"))

    assert registry.is_available("dify.doc_extractor_v2")


def test_dify_bridge_side_effectful_maps_to_destructive(monkeypatch):
    monkeypatch.setenv("SB_DIFY_ENABLED", "true")
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.dify.registry_bridge import DifyRegistryBridge
    from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType
    from brain.kernel.contracts import SafetyClass

    registry = ToolRegistry()
    bridge = DifyRegistryBridge(registry)
    spec = DifyAppSpec(
        app_id="email-sender",
        app_name="Email Sender",
        description="Sends email",
        app_type=DifyAppType.WORKFLOW,
        side_effectful=True,
    )
    bridge.register_app(spec)
    assert registry._specs["dify.email_sender"].safety_class == SafetyClass.DESTRUCTIVE


def test_register_all_registers_starter_apps(monkeypatch):
    monkeypatch.setenv("SB_DIFY_ENABLED", "true")
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")

    from brain.integrations.dify.registry_bridge import DifyRegistryBridge, starter_app_specs
    from brain.kernel.tooling.registry import ToolRegistry

    registry = ToolRegistry()
    bridge = DifyRegistryBridge(registry)
    bridge.register_all()

    starter_ids = {spec.tool_id for spec in starter_app_specs()}
    assert starter_ids.issubset(set(registry.list_ids()))
    spec = registry.get("dify.doc_extract")
    assert spec is not None
    assert spec.metadata["adapter_kind"] == "dify"
    assert spec.metadata["input_schema"]["type"] == "object"


def test_dify_bridge_requires_approval_maps_to_destructive(monkeypatch):
    monkeypatch.setenv("SB_DIFY_ENABLED", "true")
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.dify.registry_bridge import DifyRegistryBridge
    from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType
    from brain.kernel.contracts import SafetyClass

    registry = ToolRegistry()
    bridge = DifyRegistryBridge(registry)
    spec = DifyAppSpec(
        app_id="review-gated",
        app_name="Review Gated",
        description="Network call that still requires approval",
        app_type=DifyAppType.CHAT,
        requires_approval=True,
    )
    bridge.register_app(spec)
    assert registry._specs["dify.review_gated"].safety_class == SafetyClass.DESTRUCTIVE


def test_dify_bridge_callable_invokes_client(monkeypatch):
    monkeypatch.setenv("SB_DIFY_ENABLED", "true")
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")

    from brain.kernel.tooling.registry import ToolRegistry
    from brain.integrations.dify.registry_bridge import DifyRegistryBridge
    from brain.integrations.dify.contracts import DifyResult
    from brain.integrations.dify.client import DifyClient

    registry = ToolRegistry()
    mock_client = MagicMock(spec=DifyClient)
    mock_client.invoke.return_value = DifyResult(
        app_id="chat1", success=True, answer="42", conversation_id="c1"
    )
    bridge = DifyRegistryBridge(registry, client=mock_client)
    bridge.register_app(_make_chat_spec("chat1"))

    fn = registry._callables["dify.chat1"]
    data = fn(query="what is the answer?")
    assert data["answer"] == "42"


# ---------------------------------------------------------------------------
# Normalization edge cases
# ---------------------------------------------------------------------------


def test_invoke_workflow_failed_status(monkeypatch):
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")
    from brain.integrations.dify.client import DifyClient

    client = DifyClient()
    response = {
        "task_id": "t1",
        "data": {"status": "failed", "outputs": {}},
    }
    with patch.object(client, "_request_with_retry", return_value=response):
        result = client.invoke_workflow(_make_workflow_spec(), inputs={})

    assert result.success is False
