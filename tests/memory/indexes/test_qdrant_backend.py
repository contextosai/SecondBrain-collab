"""Conformance tests for the Qdrant backend (local mode)."""

from __future__ import annotations

import pytest

from tests.memory.indexes._shared import conformance_suite, skip_if_unavailable


@pytest.fixture
def backend(tmp_path, monkeypatch):
    skip_if_unavailable("qdrant")
    monkeypatch.delenv("SB_QDRANT_URL", raising=False)
    from brain.memory.indexes.qdrant_backend import QdrantVectorBackend

    b = QdrantVectorBackend(tmp_path, "test_qdrant", vector_dim=8)
    yield b
    b.close()


def test_qdrant_backend_passes_conformance(backend):
    conformance_suite(backend)


def test_qdrant_backend_uuid_round_trip(tmp_path, monkeypatch):
    skip_if_unavailable("qdrant")
    monkeypatch.delenv("SB_QDRANT_URL", raising=False)
    from brain.memory.indexes.qdrant_backend import QdrantVectorBackend

    b = QdrantVectorBackend(tmp_path, "uuids", vector_dim=4)
    uuid_id = "12345678-1234-1234-1234-123456789012"
    string_id = "non-uuid-string-id"
    b.upsert(
        ids=[uuid_id, string_id],
        embeddings=[[1.0, 0, 0, 0], [0, 1.0, 0, 0]],
        documents=["a", "b"],
        metadatas=[{}, {}],
    )
    rows = {row.id for row in b.export_all()}
    assert uuid_id in rows and string_id in rows
    b.close()
