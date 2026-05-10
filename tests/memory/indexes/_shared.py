"""Shared backend-agnostic test fixtures and a reusable conformance suite."""

from __future__ import annotations

import pytest

from brain.memory.indexes.factory import is_backend_available

_VEC_A = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]
_VEC_B = [0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3]
_QUERY = [0.15, 0.25, 0.35, 0.45, 0.55, 0.65, 0.75, 0.85]


def skip_if_unavailable(name: str) -> None:
    if not is_backend_available(name):
        pytest.skip(f"{name} not installed")


def conformance_suite(backend) -> None:
    """Run the shared conformance suite against a backend instance.

    The instance must be empty at start; the caller is responsible for
    constructing/destroying it.
    """
    backend.upsert(
        ids=["a", "b"],
        embeddings=[_VEC_A, _VEC_B],
        documents=["doc-a", "doc-b"],
        metadatas=[{"category": "x", "tag": "alpha"}, {"category": "y", "tag": "beta"}],
    )
    assert backend.count() == 2

    result = backend.query(query_embedding=_QUERY, top_k=2)
    assert set(result.ids) == {"a", "b"}
    assert len(result.distances) == 2
    assert all(0.0 <= d <= 2.5 for d in result.distances)
    assert {meta.get("category") for meta in result.metadatas} == {"x", "y"}

    filtered = backend.query(query_embedding=_QUERY, top_k=2, where={"category": "x"})
    assert filtered.ids == ["a"]

    exported = list(backend.export_all())
    assert {row.id for row in exported} == {"a", "b"}
    for row in exported:
        assert len(row.embedding) == 8
        assert row.metadata.get("category") in {"x", "y"}

    backend.delete(ids=["a"])
    assert backend.count() == 1
    after = backend.query(query_embedding=_QUERY, top_k=2)
    assert "a" not in after.ids

    backend.reset()
    assert backend.count() == 0
