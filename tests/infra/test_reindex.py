"""Tests for reindex: clear_all on stores and end-to-end reindex flow."""

import pytest

from brain.ingest import IngestOptions, IngestService, ReindexIntegrityService
from brain.ingest.chunker import Chunk
from brain.state import run_migrations
from brain.state.file_hashes import FileHashStore
from brain.state.vector_store import VectorStore

pytestmark = [pytest.mark.slow]


@pytest.fixture
def tmp_db(tmp_path):
    db_path = tmp_path / "test.db"
    run_migrations(db_path)
    return db_path


@pytest.fixture
def vector_store(tmp_path):
    return VectorStore(persist_dir=tmp_path / "chroma")


@pytest.fixture
def file_hash_store(tmp_db):
    return FileHashStore(tmp_db)


# ── clear_all: VectorStore ──────────────────────────────────────────


def test_clear_all_vector_store(vector_store):
    chunks = [
        Chunk(content="alpha bravo", source_path="a.md", chunk_index=0, heading="H", doc_title="A"),
        Chunk(
            content="charlie delta", source_path="b.md", chunk_index=0, heading="H", doc_title="B"
        ),
    ]
    vector_store.add_chunks(chunks)
    assert vector_store.count() == 2

    removed = vector_store.clear_all()
    assert removed == 2
    assert vector_store.count() == 0


def test_clear_all_vector_store_empty(vector_store):
    assert vector_store.clear_all() == 0


def test_clear_all_vector_store_resets_collection_dimension(vector_store, monkeypatch):
    chunks = [
        Chunk(content="alpha bravo", source_path="a.md", chunk_index=0, heading="H", doc_title="A"),
    ]

    monkeypatch.setattr(vector_store, "_encode", lambda texts: [[0.1, 0.2, 0.3] for _ in texts])
    vector_store.add_chunks(chunks)
    assert vector_store.count() == 1

    removed = vector_store.clear_all()
    assert removed == 1

    monkeypatch.setattr(vector_store, "_encode", lambda texts: [[0.1, 0.2] for _ in texts])
    vector_store.add_chunks(chunks)
    assert vector_store.count() == 1


# ── clear_all: FileHashStore ────────────────────────────────────────


def test_clear_all_file_hash_store(file_hash_store, tmp_path):
    # Create real files so record_ingest can stat them
    f1 = tmp_path / "one.md"
    f2 = tmp_path / "two.md"
    f1.write_text("one")
    f2.write_text("two")

    file_hash_store.record_ingest(f1, "hash1", 3)
    file_hash_store.record_ingest(f2, "hash2", 5)
    assert len(file_hash_store.get_all_tracked_paths()) == 2

    removed = file_hash_store.clear_all()
    assert removed == 2
    assert len(file_hash_store.get_all_tracked_paths()) == 0


def test_clear_all_file_hash_store_empty(file_hash_store):
    assert file_hash_store.clear_all() == 0


# ── end-to-end reindex ──────────────────────────────────────────────


def test_reindex_end_to_end(tmp_path):
    """Full clear + re-ingest cycle produces correct counts."""
    from brain.ingest import IngestOptions, IngestService
    from brain.state import EventLog, run_migrations

    db_path = tmp_path / "state.db"
    run_migrations(db_path)

    vector_store = VectorStore(persist_dir=tmp_path / "chroma")
    file_hash_store = FileHashStore(db_path)
    event_log = EventLog(db_path)

    # Create content to ingest
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note1.md").write_text(
        "# Note One\n\n"
        "Decision: keep the ingestion pipeline local-first for reliability.\n\n"
        "Action: verify the vector index after each rebuild and capture follow-up work items.\n\n"
        "This note has enough structure, entities, and durable content to be indexed cleanly."
    )
    (vault / "note2.md").write_text(
        "# Note Two\n\n"
        "Project Phoenix coordinates product, design, and platform changes for the release.\n\n"
        "Question: which schema changes need a compatibility window and who owns the rollout?"
    )

    ingest_options = IngestOptions(
        supported_extensions=(".md",),
        recursive=True,
        skip_hidden=True,
        incremental=False,
        force=True,
        max_chunk_size=500,
        overlap=50,
        continue_on_error=True,
    )

    svc = IngestService(vector_store, file_hash_store, event_log)

    # First ingest
    summary1 = svc.ingest_path(vault, ingest_options)
    assert summary1.indexed_count == 2
    assert vector_store.count() > 0
    first_count = vector_store.count()

    # Clear everything
    vc = vector_store.clear_all()
    hc = file_hash_store.clear_all()
    assert vc == first_count
    assert hc == 2
    assert vector_store.count() == 0
    assert len(file_hash_store.get_all_tracked_paths()) == 0

    # Re-ingest should produce the same result
    summary2 = svc.ingest_path(vault, ingest_options)
    assert summary2.indexed_count == 2
    assert vector_store.count() == first_count


def test_reingest_replaces_stale_chunks_for_same_path(tmp_path):
    db_path = tmp_path / "state.db"
    run_migrations(db_path)
    vector_store = VectorStore(persist_dir=tmp_path / "chroma")
    file_hash_store = FileHashStore(db_path)
    from brain.state import EventLog

    event_log = EventLog(db_path)
    svc = IngestService(vector_store, file_hash_store, event_log)
    opts = IngestOptions(supported_extensions=(".md",), incremental=False, force=True)

    note = tmp_path / "note.md"
    note.write_text(
        "# Note\n\n"
        "Decision: split the state database into focused logical domains.\n\n"
        "Action: migrate runtime, memory, work, and knowledge tables without losing provenance.\n\n"
        + ("alpha " * 800),
        encoding="utf-8",
    )
    first = svc.ingest_path(note, opts)
    assert first.indexed_count == 1
    first_count = vector_store.count_by_path(str(note.resolve()))
    assert first_count > 1

    note.write_text("# Note\nshort body", encoding="utf-8")
    second = svc.ingest_path(note, opts)
    assert second.indexed_count == 1
    second_count = vector_store.count_by_path(str(note.resolve()))
    assert second_count >= 0
    assert second_count < first_count


def test_vector_write_failure_does_not_record_file_hash(tmp_path, monkeypatch):
    db_path = tmp_path / "state.db"
    run_migrations(db_path)
    vector_store = VectorStore(persist_dir=tmp_path / "chroma")
    file_hash_store = FileHashStore(db_path)
    from brain.state import EventLog

    event_log = EventLog(db_path)
    svc = IngestService(vector_store, file_hash_store, event_log)
    opts = IngestOptions(
        supported_extensions=(".md",),
        incremental=False,
        force=True,
        continue_on_error=False,
    )

    note = tmp_path / "broken.md"
    note.write_text(
        "# Broken\n\nDecision: retain integrity when vector writes fail.\n\n"
        "Action: do not record file hashes until embeddings have been written successfully.",
        encoding="utf-8",
    )

    def _boom(chunks):
        _ = chunks
        raise RuntimeError("vector write failed")

    monkeypatch.setattr(vector_store, "add_chunks", _boom)
    with pytest.raises(RuntimeError, match="vector write failed"):
        svc.ingest_path(note, opts)

    assert file_hash_store.get_record(str(note.resolve())) is None


def test_reindex_integrity_verify_and_repair(tmp_path):
    db_path = tmp_path / "state.db"
    run_migrations(db_path)
    vector_store = VectorStore(persist_dir=tmp_path / "chroma")
    file_hash_store = FileHashStore(db_path)
    from brain.state import EventLog

    event_log = EventLog(db_path)
    svc = IngestService(vector_store, file_hash_store, event_log)
    integrity = ReindexIntegrityService(svc)
    opts = IngestOptions(supported_extensions=(".md",), incremental=False, force=True)

    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "note.md"
    note.write_text(
        "# Note\n\n"
        "Decision: preserve deterministic indexing behavior across rebuilds.\n\n"
        "Action: compare tracked chunk counts with vector chunk counts during verification.",
        encoding="utf-8",
    )
    svc.ingest_path(vault, opts)

    vector_store.delete_by_path(str(note.resolve()))
    report = integrity.verify(vault, opts)
    assert report.ok is False
    assert any("vector_count_mismatch" in row.reasons for row in report.drifted)

    repaired = integrity.repair(report.drifted, opts)
    assert repaired.repaired == 1
    assert repaired.failed == 0

    clean = integrity.verify(vault, opts)
    assert clean.ok is True
