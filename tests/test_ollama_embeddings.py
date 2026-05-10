"""Tests for OllamaEmbeddingBackend and build_embedding_backend() factory."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# OllamaEmbeddingBackend
# ---------------------------------------------------------------------------


def _make_backend(**kwargs):
    from brain.providers.ollama_embeddings import OllamaEmbeddingBackend

    return OllamaEmbeddingBackend(**kwargs)


def test_backend_reads_env_model(monkeypatch):
    monkeypatch.setenv("SB_OLLAMA_EMBED_MODEL", "nomic-embed-text")
    monkeypatch.setenv("SB_OLLAMA_HOST", "http://myhost:11434")
    b = _make_backend()
    assert b.model == "nomic-embed-text"
    assert b.host == "http://myhost:11434"


def test_backend_param_overridden_by_env(monkeypatch):
    monkeypatch.setenv("SB_OLLAMA_EMBED_MODEL", "env-model")
    b = _make_backend(model="param-model")
    assert b.model == "env-model"


def test_backend_default_model_used_when_no_env(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    b = _make_backend()
    assert b.model == "nomic-embed-text"


def test_backend_mode_is_ollama():
    b = _make_backend()
    assert b.mode == "ollama"


def test_backend_model_name_property():
    b = _make_backend(model="mxbai-embed-large")
    assert b.model_name == "mxbai-embed-large"


def test_encode_empty_returns_empty():
    b = _make_backend()
    # Does not call the client for empty input
    result = b.encode([])
    assert result == []


def test_encode_calls_client_embed(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.embeddings = [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    mock_client.embed.return_value = mock_response

    b = _make_backend(model="nomic-embed-text")
    with patch(
        "brain.providers.ollama_embeddings.OllamaEmbeddingBackend._get_client",
        return_value=mock_client,
    ):
        result = b.encode(["hello", "world"])

    mock_client.embed.assert_called_once_with(model="nomic-embed-text", input=["hello", "world"])
    assert len(result) == 2
    assert result[0] == [0.1, 0.2, 0.3]


def test_encode_raises_on_empty_response(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.embeddings = []
    mock_client.embed.return_value = mock_response

    b = _make_backend(model="nomic-embed-text")
    with patch(
        "brain.providers.ollama_embeddings.OllamaEmbeddingBackend._get_client",
        return_value=mock_client,
    ):
        with pytest.raises(RuntimeError, match="empty embeddings"):
            b.encode(["hello"])


def test_encode_raises_on_client_error(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    mock_client = MagicMock()
    mock_client.embed.side_effect = ConnectionRefusedError("refused")

    b = _make_backend(model="nomic-embed-text")
    with patch(
        "brain.providers.ollama_embeddings.OllamaEmbeddingBackend._get_client",
        return_value=mock_client,
    ):
        with pytest.raises(RuntimeError, match="Ollama embedding call failed"):
            b.encode(["hello"])


def test_health_check_true_when_list_succeeds(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    mock_client = MagicMock()
    mock_client.list.return_value = MagicMock()

    b = _make_backend()
    with patch(
        "brain.providers.ollama_embeddings.OllamaEmbeddingBackend._get_client",
        return_value=mock_client,
    ):
        assert b.health_check() is True


def test_health_check_false_on_error(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    mock_client = MagicMock()
    mock_client.list.side_effect = OSError("connect failed")

    b = _make_backend()
    with patch(
        "brain.providers.ollama_embeddings.OllamaEmbeddingBackend._get_client",
        return_value=mock_client,
    ):
        assert b.health_check() is False


def test_get_client_raises_if_ollama_not_installed(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    b = _make_backend()
    with patch.dict("sys.modules", {"ollama": None}):
        b._client = None  # reset cache
        with pytest.raises((RuntimeError, ImportError)):
            b._get_client()


# ---------------------------------------------------------------------------
# build_embedding_backend() factory
# ---------------------------------------------------------------------------


def test_factory_returns_ollama_backend_when_env_set(monkeypatch):
    monkeypatch.setenv("SB_OLLAMA_EMBED_MODEL", "nomic-embed-text")
    monkeypatch.delenv("SB_EMBED_PROVIDER", raising=False)
    from brain.providers.embedding_factory import build_embedding_backend

    backend = build_embedding_backend()
    # The factory now returns the OllamaProvider wrapper around OllamaEmbeddingBackend.
    assert backend.mode == "ollama"
    assert backend.model_name == "nomic-embed-text"


def test_factory_returns_memory_backend_when_env_unset(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    monkeypatch.delenv("SB_EMBED_PROVIDER", raising=False)
    for k in ("VOYAGE_API_KEY", "OPENAI_API_KEY", "COHERE_API_KEY", "JINA_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    from brain.providers.embedding_factory import build_embedding_backend

    backend = build_embedding_backend()
    # Auto chain with no API keys lands on the sentence-transformers wrapper
    # (or falls through to hash if no model can be loaded locally).
    assert type(backend).__name__ == "SentenceTransformerProvider"
    assert backend.mode in ("model", "hash")


def test_factory_hash_embedding_still_works(monkeypatch):
    """Hash embedding is reachable via the factory-returned backend."""
    monkeypatch.setenv("SB_EMBED_PROVIDER", "hash")
    from brain.providers.embedding_factory import build_embedding_backend

    backend = build_embedding_backend(hash_dim=64)
    assert backend.mode == "hash"
    vec = backend.encode(["hello world"])[0]
    assert len(vec) == 64
    import math

    norm = math.sqrt(sum(v * v for v in vec))
    assert abs(norm - 1.0) < 1e-6 or norm == 0.0


def test_hash_embedding_uses_subword_and_phrase_features(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    from brain.memory.embeddings import MemoryEmbeddingBackend, cosine_similarity

    left = MemoryEmbeddingBackend.hash_embedding("deploy rollback plan", dim=128)
    related = MemoryEmbeddingBackend.hash_embedding("deployment rollback plan", dim=128)
    unrelated = MemoryEmbeddingBackend.hash_embedding("vegetarian dinner menu", dim=128)

    assert cosine_similarity(left, related) > cosine_similarity(left, unrelated)


def test_factory_passes_memory_backend_kwargs(monkeypatch):
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    monkeypatch.delenv("SB_EMBED_PROVIDER", raising=False)
    for k in ("VOYAGE_API_KEY", "OPENAI_API_KEY", "COHERE_API_KEY", "JINA_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    from brain.providers.embedding_factory import build_embedding_backend

    backend = build_embedding_backend(
        model_name="custom-model",
        fallback_model_names=["fallback-a", "fallback-b"],
        hash_dim=64,
    )

    # The wrapper exposes the legacy backend's metadata via its _backend attr.
    assert type(backend).__name__ == "SentenceTransformerProvider"
    inner = backend._backend  # noqa: SLF001
    assert getattr(inner, "model_name") == "custom-model"
    assert getattr(inner, "_fallback_model_names") == ["fallback-a", "fallback-b"]
    assert getattr(inner, "_hash_dim") == 64


def test_vector_store_uses_embedding_factory(monkeypatch, tmp_path):
    class _StubBackend:
        model_name = "stub"

        def encode(self, texts):
            return [[0.1, 0.2, 0.3] for _ in texts]

    stub_backend = _StubBackend()
    monkeypatch.setattr(
        "brain.state.vector_store.build_embedding_backend", lambda **_: stub_backend
    )

    from brain.state.vector_store import VectorStore

    store = VectorStore(persist_dir=tmp_path / "chroma")
    assert store.embedding_backend is stub_backend


def test_memory_semantic_index_uses_embedding_factory(monkeypatch, tmp_path):
    class _StubBackend:
        mode = "stub"

        def encode(self, texts):
            return [[1.0, 0.0, 0.0] for _ in texts]

    stub_backend = _StubBackend()
    monkeypatch.setattr("brain.memory.retriever.build_embedding_backend", lambda **_: stub_backend)

    from brain.memory.retriever import MemorySemanticIndex

    semantic = MemorySemanticIndex(tmp_path / "memory")
    assert semantic.embedding_backend is stub_backend


def test_memory_consolidator_uses_embedding_factory(monkeypatch, test_env):
    _ = test_env

    class _StubBackend:
        mode = "stub"

        def encode(self, texts):
            return [[1.0, 0.0, 0.0] for _ in texts]

    stub_backend = _StubBackend()
    monkeypatch.setattr(
        "brain.memory.consolidator.build_embedding_backend", lambda **_: stub_backend
    )

    from brain.config import get_settings
    from brain.memory import MemoryPolicy, MemoryStore
    from brain.memory.consolidator import MemoryConsolidator
    from brain.state import EventLog, run_migrations

    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = MemoryStore(settings.paths.db_path, event_log=EventLog(settings.paths.db_path))

    consolidator = MemoryConsolidator(store, policy=MemoryPolicy(settings.memory))
    assert consolidator.embedding_backend is stub_backend
