"""Conformance tests for the sqlite-vec backend (lite mode)."""

from __future__ import annotations

import pytest

from tests.memory.indexes._shared import conformance_suite, skip_if_unavailable

pytestmark = [pytest.mark.slow]


@pytest.fixture
def backend(tmp_path):
    skip_if_unavailable("sqlite_vec")
    from brain.memory.indexes.sqlite_vec_backend import SqliteVecBackend

    b = SqliteVecBackend(tmp_path, "test_lite", vector_dim=8)
    yield b
    b.close()


def test_sqlite_vec_backend_passes_conformance(backend):
    conformance_suite(backend)


def test_sqlite_vec_backend_shares_one_db_file(tmp_path):
    skip_if_unavailable("sqlite_vec")
    from brain.memory.indexes.sqlite_vec_backend import SqliteVecBackend

    a = SqliteVecBackend(tmp_path, "alpha", vector_dim=4)
    b = SqliteVecBackend(tmp_path, "beta", vector_dim=4)
    a.upsert(ids=["1"], embeddings=[[1.0, 0, 0, 0]], documents=["d"], metadatas=[{}])
    b.upsert(ids=["2"], embeddings=[[0, 1.0, 0, 0]], documents=["d"], metadatas=[{}])
    assert a.count() == 1
    assert b.count() == 1
    # Both backends share the same retrieval.sqlite file in tmp_path
    assert (tmp_path / "retrieval.sqlite").exists()
    a.close()
    b.close()
