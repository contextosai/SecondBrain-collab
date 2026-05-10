"""Conformance tests for InMemoryVectorBackend (no deps required)."""

from __future__ import annotations

import pytest

from brain.memory.indexes.memory_backend import InMemoryVectorBackend
from tests.memory.indexes._shared import conformance_suite


@pytest.fixture
def backend(tmp_path):
    b = InMemoryVectorBackend(tmp_path, "memories")
    yield b
    b.close()


def test_memory_backend_passes_conformance(backend):
    conformance_suite(backend)


def test_memory_backend_filter_with_no_matches(backend):
    backend.upsert(
        ids=["a"],
        embeddings=[[1.0, 0.0]],
        documents=["x"],
        metadatas=[{"category": "x"}],
    )
    result = backend.query(query_embedding=[1.0, 0.0], top_k=5, where={"category": "missing"})
    assert result.ids == []


def test_memory_backend_replace_on_upsert(backend):
    backend.upsert(ids=["a"], embeddings=[[1.0, 0.0]], documents=["v1"], metadatas=[{"v": 1}])
    backend.upsert(ids=["a"], embeddings=[[0.0, 1.0]], documents=["v2"], metadatas=[{"v": 2}])
    assert backend.count() == 1
    rows = list(backend.export_all())
    assert rows[0].document == "v2"
    assert rows[0].metadata.get("v") == 2
