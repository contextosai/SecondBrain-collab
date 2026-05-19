"""Tests for semantic near-duplicate dedup at ingest."""

from __future__ import annotations

import pytest

from brain.ingest.chunker import Chunk
from brain.state.vector_store import VectorStore

pytestmark = [pytest.mark.slow]


class _PerTextBackend:
    """Embedding backend that returns deterministic vectors keyed by text."""

    model_name = "stub"

    def __init__(self, embeddings_by_text: dict[str, list[float]]):
        self.embeddings_by_text = embeddings_by_text
        self.encoded: list[str] = []

    def encode(self, texts):
        self.encoded.extend(texts)
        out = []
        for t in texts:
            if t in self.embeddings_by_text:
                out.append(self.embeddings_by_text[t])
            else:
                # Default: hash-derived three-dim vector
                h = hash(t) & 0xFFFF
                out.append([(h % 100) / 100.0, ((h >> 8) % 100) / 100.0, 0.5])
        return out


def _chunk(content: str, *, source: str, heading: str, idx: int = 0) -> Chunk:
    from pathlib import Path

    return Chunk(
        content=content,
        source_path=Path(source),
        heading=heading,
        start_char=0,
        end_char=len(content),
        chunk_index=idx,
    )


def test_near_dup_dedup_suppresses_duplicate_across_sources(monkeypatch, tmp_path):
    """Two near-identical chunks from different files: only one persists."""
    pytest.importorskip("chromadb")

    # Same vector for the two near-identical texts; different vector for the unrelated one.
    backend = _PerTextBackend(
        {
            "the migration plan begins on may 12": [1.0, 0.0, 0.0],
            "the migration plan begins on may 12 ": [1.0, 0.0, 0.0],
            "an unrelated note about something else": [0.0, 1.0, 0.0],
        }
    )
    monkeypatch.setattr("brain.state.vector_store.build_embedding_backend", lambda **_: backend)
    monkeypatch.setenv("SB_NEAR_DUP_THRESHOLD", "0.97")

    store = VectorStore(persist_dir=tmp_path / "chroma")

    c1 = _chunk(
        "the migration plan begins on may 12",
        source="/v/launch.md",
        heading="A",
    )
    added1 = store.add_chunks([c1])
    assert added1 == 1

    # Same content from a different source — should be suppressed as near-dup.
    c2 = _chunk(
        "the migration plan begins on may 12 ",
        source="/v/notes.md",
        heading="B",
    )
    added2 = store.add_chunks([c2])
    assert added2 == 0, "Near-duplicate from different source should be suppressed"

    # Distinct content — should be added.
    c3 = _chunk(
        "an unrelated note about something else",
        source="/v/other.md",
        heading="C",
    )
    added3 = store.add_chunks([c3])
    assert added3 == 1


def test_near_dup_dedup_disabled_via_env(monkeypatch, tmp_path):
    pytest.importorskip("chromadb")

    backend = _PerTextBackend(
        {
            "duplicate text": [1.0, 0.0, 0.0],
            "duplicate text ": [1.0, 0.0, 0.0],
        }
    )
    monkeypatch.setattr("brain.state.vector_store.build_embedding_backend", lambda **_: backend)
    monkeypatch.setenv("SB_NEAR_DUP_THRESHOLD", "0")

    store = VectorStore(persist_dir=tmp_path / "chroma")

    c1 = _chunk("duplicate text", source="/v/a.md", heading="A")
    c2 = _chunk("duplicate text ", source="/v/b.md", heading="B")
    assert store.add_chunks([c1]) == 1
    assert store.add_chunks([c2]) == 1, "Disabled dedup must accept both"


def test_add_chunks_dedups_identical_ids_within_batch(monkeypatch, tmp_path):
    """Two chunks that hash identically (same heading + text + char range)
    must not raise Chroma's DuplicateIDError. Real-world trigger: a markdown
    file with two sections sharing the same heading whose first chunk is the
    same paragraph."""
    pytest.importorskip("chromadb")

    backend = _PerTextBackend({})
    monkeypatch.setattr("brain.state.vector_store.build_embedding_backend", lambda **_: backend)
    monkeypatch.setenv("SB_NEAR_DUP_THRESHOLD", "0")

    store = VectorStore(persist_dir=tmp_path / "chroma")

    c1 = _chunk("## Summary\n\nshared opener", source="/v/doc.md", heading="Summary")
    c2 = _chunk("## Summary\n\nshared opener", source="/v/doc.md", heading="Summary")
    assert f"{c1.source_path}#{c1.chunk_hash}" == f"{c2.source_path}#{c2.chunk_hash}", (
        "Test setup: chunks must hash identically to exercise the dedup path"
    )

    added = store.add_chunks([c1, c2])
    assert added == 1


def test_near_dup_dedup_keeps_distinct_concepts(monkeypatch, tmp_path):
    pytest.importorskip("chromadb")

    backend = _PerTextBackend(
        {
            "alpha concept": [1.0, 0.0, 0.0],
            "beta concept": [0.0, 1.0, 0.0],
            "gamma concept": [0.0, 0.0, 1.0],
        }
    )
    monkeypatch.setattr("brain.state.vector_store.build_embedding_backend", lambda **_: backend)
    monkeypatch.setenv("SB_NEAR_DUP_THRESHOLD", "0.97")

    store = VectorStore(persist_dir=tmp_path / "chroma")
    a = _chunk("alpha concept", source="/v/a.md", heading="A")
    b = _chunk("beta concept", source="/v/b.md", heading="B")
    c = _chunk("gamma concept", source="/v/c.md", heading="C")
    assert store.add_chunks([a]) == 1
    assert store.add_chunks([b]) == 1
    assert store.add_chunks([c]) == 1
