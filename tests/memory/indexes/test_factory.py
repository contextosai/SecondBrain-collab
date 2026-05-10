"""Tests for the backend factory and env-driven selection."""

from __future__ import annotations

import pytest

from brain.memory.indexes.factory import (
    VECTOR_BACKEND_NAMES,
    build_backend,
    default_backend_for_dir,
    is_backend_available,
)
from brain.memory.indexes.memory_backend import InMemoryVectorBackend

pytestmark = [pytest.mark.slow]


def test_vector_backend_names_includes_all_five():
    assert set(VECTOR_BACKEND_NAMES) == {"lancedb", "chroma", "sqlite_vec", "qdrant", "memory"}


def test_factory_falls_back_to_memory_when_backend_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_VECTOR_BACKEND", "qdrant")
    # Force the qdrant import path to fail by patching the module flag
    import brain.memory.indexes.qdrant_backend as qmod

    original_client = qmod.QdrantClient
    qmod.QdrantClient = None
    try:
        b = build_backend(tmp_path, "fallback_test")
        assert isinstance(b, InMemoryVectorBackend)
    finally:
        qmod.QdrantClient = original_client


def test_factory_raises_when_fallback_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_VECTOR_BACKEND", "qdrant")
    import brain.memory.indexes.qdrant_backend as qmod

    original_client = qmod.QdrantClient
    qmod.QdrantClient = None
    try:
        with pytest.raises(Exception):
            build_backend(tmp_path, "fail_test", fallback_to_memory=False)
    finally:
        qmod.QdrantClient = original_client


def test_factory_unknown_backend_raises(tmp_path):
    with pytest.raises(ValueError, match="Unknown vector backend"):
        build_backend(tmp_path, "x", backend="not_a_backend")


def test_factory_explicit_memory_backend(tmp_path):
    b = build_backend(tmp_path, "x", backend="memory")
    assert isinstance(b, InMemoryVectorBackend)


def test_default_backend_for_dir_detects_chroma(tmp_path):
    (tmp_path / "chroma.sqlite3").write_text("")
    assert default_backend_for_dir(tmp_path) == "chroma"


def test_default_backend_for_dir_detects_lance(tmp_path):
    (tmp_path / "memories.lance").mkdir()
    assert default_backend_for_dir(tmp_path) == "lancedb"


def test_default_backend_for_dir_falls_through(tmp_path, monkeypatch):
    monkeypatch.delenv("SB_VECTOR_BACKEND", raising=False)
    assert default_backend_for_dir(tmp_path) == "lancedb"


def test_is_backend_available_memory_always_true():
    assert is_backend_available("memory") is True
