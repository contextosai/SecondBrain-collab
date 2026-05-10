"""Tests for backend → backend migration helpers and auto-migrate hook."""

from __future__ import annotations

import pytest

from brain.memory.indexes.factory import build_backend, is_backend_available
from brain.memory.indexes.memory_backend import InMemoryVectorBackend
from brain.memory.indexes.migration import (
    auto_migrate_chroma,
    copy_backend,
    detect_legacy_chroma,
)

pytestmark = [pytest.mark.slow]


def _seed(backend, n: int = 5) -> None:
    backend.upsert(
        ids=[f"id-{i}" for i in range(n)],
        embeddings=[[float(i), float(i + 1), 0.0, 0.0] for i in range(n)],
        documents=[f"doc-{i}" for i in range(n)],
        metadatas=[{"category": "x" if i % 2 else "y"} for i in range(n)],
    )


def test_copy_backend_moves_all_rows_in_memory(tmp_path):
    src = InMemoryVectorBackend(tmp_path / "a", "src")
    dst = InMemoryVectorBackend(tmp_path / "b", "dst")
    _seed(src, 10)
    stats = copy_backend(src, dst)
    assert stats.rows == 10
    assert stats.skipped == 0
    assert dst.count() == 10


def test_copy_backend_skips_rows_with_empty_embedding(tmp_path):
    src = InMemoryVectorBackend(tmp_path / "a", "src")
    dst = InMemoryVectorBackend(tmp_path / "b", "dst")
    src.upsert(
        ids=["a", "b"],
        embeddings=[[1.0, 0], []],
        documents=["x", "y"],
        metadatas=[{}, {}],
    )
    stats = copy_backend(src, dst)
    assert stats.rows == 1
    assert stats.skipped == 1


def test_detect_legacy_chroma_directory(tmp_path):
    assert detect_legacy_chroma(tmp_path) is False
    (tmp_path / "chroma.sqlite3").write_text("")
    assert detect_legacy_chroma(tmp_path) is True


def test_detect_legacy_chroma_subdirectory(tmp_path):
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "chroma.sqlite3").write_text("")
    assert detect_legacy_chroma(tmp_path) is True


def test_auto_migrate_no_chroma_data_is_noop(tmp_path):
    stats = auto_migrate_chroma(tmp_path / "no_chroma", tmp_path / "target", "lancedb")
    assert stats == []


def test_auto_migrate_target_chroma_is_noop(tmp_path):
    (tmp_path / "chroma.sqlite3").write_text("")
    stats = auto_migrate_chroma(tmp_path, tmp_path, "chroma")
    assert stats == []


def test_auto_migrate_chroma_to_lancedb_end_to_end(tmp_path):
    if not is_backend_available("chroma") or not is_backend_available("lancedb"):
        pytest.skip("chroma and lancedb both required")

    legacy = tmp_path / "chroma"
    legacy.mkdir()
    target = tmp_path / "retrieval"
    # SB layout: <legacy>/<sub_dir>/ holds the chroma persist for one collection.
    a = build_backend(
        legacy / "memory", "secondbrain_memories", backend="chroma", fallback_to_memory=False
    )
    _seed(a, 3)
    a.close()
    b = build_backend(
        legacy / "source_evidence",
        "secondbrain_source_evidence",
        backend="chroma",
        fallback_to_memory=False,
    )
    _seed(b, 2)
    b.close()
    # Marker — make detect_legacy_chroma match.
    (legacy / "chroma.sqlite3").write_text("")

    stats = auto_migrate_chroma(legacy, target, "lancedb")
    assert stats, "expected migration stats"
    total_rows = sum(s.rows for s in stats)
    assert total_rows == 5, f"expected exactly 5 rows migrated, got {total_rows}"

    # Verify rows landed in the correct sub-dirs of the target.
    for sub, expected in (("memory", 3), ("source_evidence", 2)):
        coll = "secondbrain_memories" if sub == "memory" else "secondbrain_source_evidence"
        moved = build_backend(target / sub, coll, backend="lancedb", fallback_to_memory=False)
        assert moved.count() == expected
        moved.close()

    # Sentinel file should now block re-migration
    stats_again = auto_migrate_chroma(legacy, target, "lancedb")
    assert stats_again == []
