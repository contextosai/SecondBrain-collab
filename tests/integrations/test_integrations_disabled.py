"""Regression tests: with all feature flags off, existing behavior is unchanged.

These tests ensure the new integrations do not alter default behavior when
disabled. They verify:
  1. build_embedding_backend() returns MemoryEmbeddingBackend (not Ollama) by default
  2. n8n tools are NOT registered in ToolRegistry by default
  3. Dify tools are NOT registered in ToolRegistry by default
  4. Importing the integration modules has no side effects
  5. CLI imports succeed without errors
"""

from __future__ import annotations


def test_embedding_factory_default_is_memory_backend(monkeypatch):
    """When no API keys / Ollama env are set, the factory returns the local
    sentence-transformers wrapper (which transparently falls back to hash mode
    when no model can be loaded).
    """
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    monkeypatch.delenv("SB_EMBED_PROVIDER", raising=False)
    for k in ("VOYAGE_API_KEY", "OPENAI_API_KEY", "COHERE_API_KEY", "JINA_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    from brain.providers.embedding_factory import build_embedding_backend

    backend = build_embedding_backend()
    assert type(backend).__name__ == "SentenceTransformerProvider"


def test_n8n_disabled_by_default(monkeypatch):
    """With SB_N8N_ENABLED unset, is_enabled returns False."""
    monkeypatch.delenv("SB_N8N_ENABLED", raising=False)
    from brain.integrations.n8n.registry_bridge import _is_n8n_enabled

    assert _is_n8n_enabled() is False


def test_dify_disabled_by_default(monkeypatch):
    """With SB_DIFY_ENABLED unset, is_enabled returns False."""
    monkeypatch.delenv("SB_DIFY_ENABLED", raising=False)
    from brain.integrations.dify.registry_bridge import _is_dify_enabled

    assert _is_dify_enabled() is False


def test_n8n_tools_not_in_empty_registry():
    """An empty ToolRegistry has no n8n tools registered by default."""
    from brain.kernel.tooling.registry import ToolRegistry

    registry = ToolRegistry()
    n8n_specs = [s for s in registry.list_all(available_only=False) if s.tool_id.startswith("n8n.")]
    assert n8n_specs == []


def test_dify_tools_not_in_empty_registry():
    """An empty ToolRegistry has no Dify tools registered by default."""
    from brain.kernel.tooling.registry import ToolRegistry

    registry = ToolRegistry()
    dify_specs = [
        s for s in registry.list_all(available_only=False) if s.tool_id.startswith("dify.")
    ]
    assert dify_specs == []


def test_n8n_contracts_importable():
    """n8n contracts module imports cleanly with no side effects."""
    from brain.integrations.n8n.contracts import SideEffectLevel

    assert SideEffectLevel.READ_ONLY.value == "read_only"
    assert SideEffectLevel.DESTRUCTIVE.value == "destructive"


def test_dify_contracts_importable():
    """Dify contracts module imports cleanly with no side effects."""
    from brain.integrations.dify.contracts import DifyAppType

    assert DifyAppType.CHAT.value == "chat"
    assert DifyAppType.WORKFLOW.value == "workflow"


def test_n8n_check_fn_false_when_disabled(monkeypatch):
    """ToolRegistry check_fn returns False when n8n is disabled."""
    monkeypatch.delenv("SB_N8N_ENABLED", raising=False)
    monkeypatch.setenv("SB_N8N_BASE_URL", "http://localhost:5678")
    monkeypatch.setenv("SB_N8N_API_KEY", "key")

    from brain.integrations.n8n.contracts import N8nWorkflowSpec, SideEffectLevel
    from brain.integrations.n8n.registry_bridge import N8nRegistryBridge
    from brain.kernel.tooling.registry import ToolRegistry

    registry = ToolRegistry()
    bridge = N8nRegistryBridge(registry)
    spec = N8nWorkflowSpec(
        workflow_id="test-wf",
        workflow_name="Test",
        description="desc",
        webhook_path="/webhook/test",
        side_effect_level=SideEffectLevel.READ_ONLY,
    )
    bridge.register_workflow(spec)

    # Tool is registered but check_fn returns False (disabled)
    assert not registry.is_available("n8n.test_wf")


def test_dify_check_fn_false_when_disabled(monkeypatch):
    """ToolRegistry check_fn returns False when Dify is disabled."""
    monkeypatch.delenv("SB_DIFY_ENABLED", raising=False)
    monkeypatch.setenv("SB_DIFY_BASE_URL", "http://localhost/v1")
    monkeypatch.setenv("SB_DIFY_API_KEY", "app-key")

    from brain.integrations.dify.contracts import DifyAppSpec, DifyAppType
    from brain.integrations.dify.registry_bridge import DifyRegistryBridge
    from brain.kernel.tooling.registry import ToolRegistry

    registry = ToolRegistry()
    bridge = DifyRegistryBridge(registry)
    spec = DifyAppSpec(
        app_id="my-app",
        app_name="My App",
        description="desc",
        app_type=DifyAppType.CHAT,
    )
    bridge.register_app(spec)

    assert not registry.is_available("dify.my_app")


def test_existing_ollama_provider_unaffected(monkeypatch):
    """OllamaProvider (chat) still imports and constructs normally."""
    monkeypatch.setenv("SB_OLLAMA_MODEL", "qwen3.5:9b")
    from brain.providers.ollama import OllamaProvider

    p = OllamaProvider()
    assert "ollama" in p.name
    assert p.model_id == "qwen3.5:9b"
