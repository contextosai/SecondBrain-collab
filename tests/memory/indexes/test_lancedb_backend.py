"""Conformance tests for the LanceDB backend (default)."""

from __future__ import annotations

import pytest

from tests.memory.indexes._shared import conformance_suite, skip_if_unavailable

pytestmark = [pytest.mark.slow]


@pytest.fixture
def backend(tmp_path):
    skip_if_unavailable("lancedb")
    from brain.memory.indexes.lancedb_backend import LanceDBVectorBackend

    b = LanceDBVectorBackend(tmp_path, "test_lance", vector_dim=8)
    yield b
    b.close()


def test_lancedb_backend_passes_conformance(backend):
    conformance_suite(backend)


def test_lancedb_backend_persists_across_reopens(tmp_path):
    skip_if_unavailable("lancedb")
    from brain.memory.indexes.lancedb_backend import LanceDBVectorBackend

    b1 = LanceDBVectorBackend(tmp_path, "persist", vector_dim=4)
    b1.upsert(
        ids=["x"],
        embeddings=[[1.0, 0.0, 0.0, 0.0]],
        documents=["hello"],
        metadatas=[{"k": "v"}],
    )
    assert b1.count() == 1
    b1.close()

    b2 = LanceDBVectorBackend(tmp_path, "persist")
    assert b2.count() == 1
    rows = list(b2.export_all())
    assert rows[0].id == "x"
    assert rows[0].metadata.get("k") == "v"
    b2.close()
