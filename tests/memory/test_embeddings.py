from __future__ import annotations

import sys
from types import SimpleNamespace

from brain.providers.embedding_factory import _load_memory_embedding_backend_class


def test_memory_embedding_backend_uses_local_files_only_by_default(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    class _FakeSentenceTransformer:
        def __init__(self, name: str, **kwargs) -> None:
            _ = name
            calls.append(kwargs)
            raise RuntimeError("model not cached locally")

    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=_FakeSentenceTransformer),
    )
    monkeypatch.delenv("SB_ALLOW_EMBEDDING_DOWNLOAD", raising=False)

    backend_cls = _load_memory_embedding_backend_class()
    backend = backend_cls(model_name="missing-model", hash_dim=64)

    vectors = backend.encode(["hello world"])

    assert backend.mode == "hash"
    assert backend._model_failed is True
    assert len(vectors) == 1
    assert len(vectors[0]) == 64
    assert calls == [{"local_files_only": True}]


def test_memory_embedding_backend_allows_downloads_when_opted_in(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    class _FakeSentenceTransformer:
        def __init__(self, name: str, **kwargs) -> None:
            _ = name
            calls.append(kwargs)
            raise RuntimeError("remote download failed")

    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=_FakeSentenceTransformer),
    )
    monkeypatch.setenv("SB_ALLOW_EMBEDDING_DOWNLOAD", "1")

    backend_cls = _load_memory_embedding_backend_class()
    backend = backend_cls(model_name="missing-model", hash_dim=64)

    vectors = backend.encode(["hello world"])

    assert backend.mode == "hash"
    assert backend._model_failed is True
    assert len(vectors[0]) == 64
    assert calls == [{}]
