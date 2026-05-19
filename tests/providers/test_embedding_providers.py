"""Unit tests for the new EmbeddingProvider implementations.

Each API provider is tested with a stub SDK so the suite runs offline
and never depends on a live key. Hash + sentence-transformers wrappers
are exercised against the real factory in
``tests/providers/test_ollama_embeddings.py``; this file focuses on the new
voyage/openai/cohere/jina backends and the resolution chain.
"""

from __future__ import annotations

import json
import sys
import types

import pytest

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


def test_legacy_wrappers_expose_provider_protocol():
    from brain.providers.embedding_factory import build_embedding_backend
    from brain.providers.embeddings import EmbeddingProvider

    backend = build_embedding_backend(provider="hash", hash_dim=64)
    assert isinstance(backend, EmbeddingProvider)
    assert backend.dimension == 64
    assert backend.mode == "hash"


# ---------------------------------------------------------------------------
# Voyage
# ---------------------------------------------------------------------------


def _install_fake_voyage(monkeypatch, embeddings):
    fake = types.ModuleType("voyageai")

    class _Client:
        def __init__(self, *a, **kw):
            self.calls = []

        def embed(self, *, texts, model, input_type, output_dimension=None):
            self.calls.append({"texts": texts, "input_type": input_type, "dim": output_dimension})
            return types.SimpleNamespace(embeddings=embeddings)

        def rerank(self, **kwargs):
            return types.SimpleNamespace(results=[])

    fake.Client = _Client
    monkeypatch.setitem(sys.modules, "voyageai", fake)
    return fake


def test_voyage_provider_encodes_with_input_type(monkeypatch):
    monkeypatch.setenv("VOYAGE_API_KEY", "k")
    _install_fake_voyage(monkeypatch, embeddings=[[0.1] * 1024, [0.2] * 1024])

    from brain.providers.embeddings.voyage import VoyageProvider

    p = VoyageProvider()
    assert p.dimension == 1024
    assert p.supports_matryoshka is True
    out = p.encode(["a", "b"], input_type="query")
    assert len(out) == 2 and len(out[0]) == 1024
    assert p._client.calls[0]["input_type"] == "query"  # noqa: SLF001


def test_voyage_provider_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    from brain.providers.embeddings.base import ProviderUnavailable
    from brain.providers.embeddings.voyage import VoyageProvider

    with pytest.raises(ProviderUnavailable):
        VoyageProvider()


# ---------------------------------------------------------------------------
# OpenAI
# ---------------------------------------------------------------------------


def _install_fake_openai(monkeypatch, vectors):
    fake = types.ModuleType("openai")

    class _Embeddings:
        def __init__(self):
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            data = [types.SimpleNamespace(embedding=v) for v in vectors]
            return types.SimpleNamespace(data=data)

    class _Client:
        def __init__(self, *a, **kw):
            self.embeddings = _Embeddings()

    fake.OpenAI = _Client
    monkeypatch.setitem(sys.modules, "openai", fake)
    return fake


def test_openai_provider_passes_dimensions(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    _install_fake_openai(monkeypatch, vectors=[[0.0] * 1024])

    from brain.providers.embeddings.openai import OpenAIEmbeddingProvider

    p = OpenAIEmbeddingProvider()
    assert p.dimension == 1024
    out = p.encode(["hi"])
    assert len(out[0]) == 1024
    assert p._client.embeddings.calls[0]["dimensions"] == 1024  # noqa: SLF001


def test_openai_provider_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from brain.providers.embeddings.base import ProviderUnavailable
    from brain.providers.embeddings.openai import OpenAIEmbeddingProvider

    with pytest.raises(ProviderUnavailable):
        OpenAIEmbeddingProvider()


# ---------------------------------------------------------------------------
# Cohere
# ---------------------------------------------------------------------------


def _install_fake_cohere(monkeypatch, vectors):
    fake = types.ModuleType("cohere")

    class _Client:
        def __init__(self, *a, **kw):
            self.calls = []

        def embed(self, **kwargs):
            self.calls.append(kwargs)
            return types.SimpleNamespace(embeddings=types.SimpleNamespace(float_=vectors))

        def rerank(self, **kwargs):
            return types.SimpleNamespace(results=[])

    fake.Client = _Client
    monkeypatch.setitem(sys.modules, "cohere", fake)
    return fake


def test_cohere_provider_uses_search_query_input_type(monkeypatch):
    monkeypatch.setenv("COHERE_API_KEY", "k")
    _install_fake_cohere(monkeypatch, vectors=[[0.5] * 1536])

    from brain.providers.embeddings.cohere import CohereEmbeddingProvider

    p = CohereEmbeddingProvider()
    assert p.dimension == 1536
    out = p.encode(["q"], input_type="query")
    assert len(out[0]) == 1536
    assert p._client.calls[0]["input_type"] == "search_query"  # noqa: SLF001


# ---------------------------------------------------------------------------
# Jina (uses httpx directly — no SDK)
# ---------------------------------------------------------------------------


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


def test_jina_provider_calls_https_endpoint(monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", "k")
    payload = {"data": [{"embedding": [0.0] * 1024}]}

    fake_httpx = types.SimpleNamespace(
        post=lambda url, json, headers, timeout: _FakeResp(payload),
        Timeout=Exception,
    )
    monkeypatch.setitem(sys.modules, "httpx", fake_httpx)

    from brain.providers.embeddings.jina import JinaEmbeddingProvider

    p = JinaEmbeddingProvider()
    out = p.encode(["x"], input_type="document")
    assert len(out[0]) == 1024
    assert p.supports_matryoshka is True


# ---------------------------------------------------------------------------
# Factory resolution chain
# ---------------------------------------------------------------------------


def test_factory_explicit_voyage_when_key_set(monkeypatch):
    monkeypatch.setenv("VOYAGE_API_KEY", "k")
    monkeypatch.setenv("SB_EMBED_PROVIDER", "voyage")
    _install_fake_voyage(monkeypatch, embeddings=[[0.0] * 1024])

    from brain.providers.embedding_factory import build_embedding_backend

    backend = build_embedding_backend()
    assert backend.mode == "voyage"


def test_factory_auto_chain_is_local_first(monkeypatch):
    """Auto chain MUST land on a local backend even when API keys exist —
    API providers are explicit opt-in via SB_EMBED_PROVIDER to avoid
    surprise per-call charges."""
    monkeypatch.delenv("SB_EMBED_PROVIDER", raising=False)
    monkeypatch.delenv("SB_OLLAMA_EMBED_MODEL", raising=False)
    # Set API keys to ensure they are NOT auto-selected.
    monkeypatch.setenv("VOYAGE_API_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("COHERE_API_KEY", "k")
    monkeypatch.setenv("JINA_API_KEY", "k")

    from brain.providers.embedding_factory import build_embedding_backend

    backend = build_embedding_backend()
    assert type(backend).__name__ == "SentenceTransformerProvider"


def test_factory_unknown_provider_raises(monkeypatch):
    monkeypatch.setenv("SB_EMBED_PROVIDER", "definitely-not-a-thing")
    from brain.providers.embedding_factory import build_embedding_backend

    with pytest.raises(ValueError):
        build_embedding_backend()


def test_embeddings_benchmark_accepts_memory_fixture(tmp_path):
    from brain.cli import app
    from tests.memory.helpers import runner

    fixture = tmp_path / "memory-fixture.json"
    fixture.write_text(
        json.dumps(
            {
                "suite": "synthetic",
                "conversations": [
                    {
                        "conversation_id": "c1",
                        "turns": [
                            {
                                "turn_id": "c1_t1",
                                "role": "user",
                                "content": "The audit summary format is markdown tables.",
                            },
                            {
                                "turn_id": "c1_t2",
                                "role": "user",
                                "content": "The deployment city is Zurich.",
                            },
                        ],
                    }
                ],
                "cases": [
                    {
                        "case_id": "q1",
                        "conversation_id": "c1",
                        "question": "What audit summary format should be used?",
                        "answer": "markdown tables",
                        "gold_support_ids": ["c1_t1"],
                        "gold_nuggets": ["markdown tables"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "embeddings",
            "benchmark",
            "--providers",
            "hash",
            "--memory-fixture",
            str(fixture),
            "--top-k",
            "1",
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload[0]["benchmark_suite"] == "memory.synthetic"
    assert payload[0]["corpus_items"] == 2
    assert payload[0]["n_cases"] == 1
    assert payload[0]["embedding_mode"] == "hash"
