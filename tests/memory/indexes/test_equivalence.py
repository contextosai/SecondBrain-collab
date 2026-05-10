"""Cross-backend equivalence: same upsert + same query → overlapping top-k."""

from __future__ import annotations

import pytest

from brain.memory.indexes.factory import build_backend, is_backend_available

pytestmark = [pytest.mark.slow]

_DIM = 8
_SEED = [
    ("a", [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], "doc-a", {"category": "x"}),
    ("b", [0.9, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], "doc-b", {"category": "x"}),
    ("c", [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], "doc-c", {"category": "y"}),
    ("d", [0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0], "doc-d", {"category": "y"}),
    ("e", [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0], "doc-e", {"category": "z"}),
]
_QUERY = [0.95, 0.05, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]


@pytest.mark.parametrize("backend_name", ["lancedb", "sqlite_vec", "qdrant", "chroma"])
def test_top_k_overlap_with_in_memory(backend_name, tmp_path):
    if not is_backend_available(backend_name):
        pytest.skip(f"{backend_name} not installed")
    if not is_backend_available("memory"):
        pytest.skip("memory backend missing")

    expected = build_backend(tmp_path / "ref", "ref", backend="memory")
    actual = build_backend(tmp_path / backend_name, "actual", backend=backend_name, vector_dim=_DIM)
    for store in (expected, actual):
        store.upsert(
            ids=[s[0] for s in _SEED],
            embeddings=[s[1] for s in _SEED],
            documents=[s[2] for s in _SEED],
            metadatas=[s[3] for s in _SEED],
        )

    exp_top = expected.query(query_embedding=_QUERY, top_k=2).ids
    act_top = actual.query(query_embedding=_QUERY, top_k=2).ids
    # Top-2 must contain the strongest hit; allow ordering differences for
    # backends that round distances differently.
    assert set(act_top) >= {exp_top[0]}, f"{backend_name}: got {act_top} expected ≥ {exp_top[0]}"

    exp_filtered = expected.query(query_embedding=_QUERY, top_k=3, where={"category": "x"}).ids
    act_filtered = actual.query(query_embedding=_QUERY, top_k=3, where={"category": "x"}).ids
    assert set(act_filtered) == set(exp_filtered), (
        f"{backend_name}: filtered ids differ {act_filtered} vs {exp_filtered}"
    )

    expected.close()
    actual.close()
