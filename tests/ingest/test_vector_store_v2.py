"""VectorStore v2 — chunk_hash IDs, embedding_text, dedup, legacy migration."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.ingest.chunker import Chunk
from brain.state.vector_store import _MIGRATION_SENTINEL, VectorStore

pytestmark = [pytest.mark.slow]


class _RecordingBackend:
    """Embedding backend that records every text it encodes."""

    model_name = "stub"

    def __init__(self) -> None:
        self.encoded: list[str] = []

    def encode(self, texts):
        self.encoded.extend(texts)
        return [[0.1, 0.2, 0.3] for _ in texts]


def _store(monkeypatch, tmp_path) -> tuple[VectorStore, _RecordingBackend]:
    backend = _RecordingBackend()
    monkeypatch.setattr("brain.state.vector_store.build_embedding_backend", lambda **_: backend)
    # Disable semantic near-dup dedup in this test file: the stub backend
    # returns identical embeddings for all texts, which would make every
    # add appear as a near-dup of the first.
    monkeypatch.setenv("SB_NEAR_DUP_THRESHOLD", "0")
    return VectorStore(persist_dir=tmp_path / "chroma"), backend


def _chunk(
    content: str,
    *,
    source: str = "/tmp/sample.md",
    heading: str = "S",
    start: int = 0,
    end: int | None = None,
    idx: int = 0,
) -> Chunk:
    return Chunk(
        content=content,
        source_path=Path(source),
        heading=heading,
        start_char=start,
        end_char=end if end is not None else len(content),
        chunk_index=idx,
    )


def test_add_chunks_uses_embedding_text(monkeypatch, tmp_path):
    store, backend = _store(monkeypatch, tmp_path)
    chunks = [
        _chunk("Body text.\n<!-- secret session id -->", idx=0),
    ]
    store.add_chunks(chunks)
    # The migration sentinel may have been encoded too; just confirm
    # none of the user-facing encoded texts contain the HTML comment.
    user_texts = [t for t in backend.encoded if "sb-marker" not in t]
    assert user_texts, "user chunk should have been encoded"
    for text in user_texts:
        assert "<!--" not in text
        assert "secret session id" not in text


def test_add_chunks_id_format_uses_chunk_hash(monkeypatch, tmp_path):
    store, _ = _store(monkeypatch, tmp_path)
    chunk = _chunk("Hello world body.")
    store.add_chunks([chunk])

    # Pull the stored row and confirm ID format.
    rows = store.collection.get(where={"source_path": str(chunk.source_path)})
    ids = rows.get("ids") or []
    assert any("#" in i for i in ids)
    user_ids = [i for i in ids if "#" in i]
    assert all(len(i.split("#")[-1]) == 16 for i in user_ids)


def test_add_chunks_skips_existing_chunk_hash(monkeypatch, tmp_path):
    store, backend = _store(monkeypatch, tmp_path)
    chunks = [_chunk("Stable content body.", idx=0)]
    first = store.add_chunks(chunks)
    assert first == 1

    # Reset the recorder; a second identical pass should embed nothing.
    backend.encoded.clear()
    second = store.add_chunks(chunks)
    assert second == 0
    user_encoded = [t for t in backend.encoded if "sb-marker" not in t]
    assert user_encoded == []


def test_add_chunks_only_embeds_new_when_partially_overlapping(monkeypatch, tmp_path):
    store, backend = _store(monkeypatch, tmp_path)
    a = _chunk("Section A body.", heading="A", idx=0)
    b = _chunk("Section B body.", heading="B", start=20, end=35, idx=1)
    store.add_chunks([a, b])
    backend.encoded.clear()

    # Re-ingest with the same A but a *modified* B.
    b_edited = _chunk("Section B revised body.", heading="B", start=20, end=43, idx=1)
    added = store.add_chunks([a, b_edited])
    assert added == 1
    user_encoded = [t for t in backend.encoded if "sb-marker" not in t]
    assert any("revised" in text for text in user_encoded)
    assert not any("Section A body" in text for text in user_encoded)


def test_legacy_ids_migrated_on_first_write(monkeypatch, tmp_path):
    store, _ = _store(monkeypatch, tmp_path)

    # Pre-seed legacy IDs by hand, mimicking a pre-rework row.
    store.collection.upsert(
        ids=["/tmp/leg.md:0", "/tmp/leg.md:1"],
        embeddings=[[0.1, 0.2, 0.3], [0.1, 0.2, 0.3]],
        documents=["legacy A", "legacy B"],
        metadatas=[
            {"source_path": "/tmp/leg.md", "chunk_index": 0},
            {"source_path": "/tmp/leg.md", "chunk_index": 1},
        ],
    )
    # Confirm legacy rows are present.
    legacy_before = store.collection.get(where={"source_path": "/tmp/leg.md"})
    assert any("#" not in i for i in legacy_before.get("ids") or [])

    # First hash-based add for that path triggers migration.
    new_chunk = _chunk("New body content here.", source="/tmp/leg.md", idx=0)
    store.add_chunks([new_chunk])

    after = store.collection.get(where={"source_path": "/tmp/leg.md"})
    after_ids = after.get("ids") or []
    assert all("#" in i or i == _MIGRATION_SENTINEL for i in after_ids)


def test_migration_sentinel_excluded_from_search(monkeypatch, tmp_path):
    store, _ = _store(monkeypatch, tmp_path)
    chunk = _chunk("Search target body.")
    store.add_chunks([chunk])

    # Search results should never expose the sentinel row.
    hits = store.search("body", top_k=10)
    assert all(hit["id"] != _MIGRATION_SENTINEL for hit in hits)


def test_in_memory_get_supports_ids_filter(monkeypatch, tmp_path):
    monkeypatch.setattr("brain.state.vector_store.chromadb", None)
    store, _ = _store(monkeypatch, tmp_path)
    chunk = _chunk("In-memory probe.")
    store.add_chunks([chunk])
    ids = store.collection.get().get("ids") or []
    assert ids
    target = ids[0]
    rows = store.collection.get(ids=[target])
    assert rows.get("ids") == [target]
