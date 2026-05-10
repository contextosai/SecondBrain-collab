"""IngestService.ingest_batch — multi-path ingest with one aggregate report."""

from __future__ import annotations

import pytest

from brain.ingest import IngestOptions, IngestService
from brain.ingest.service import BatchReport
from brain.state import EventLog, run_migrations
from brain.state.file_hashes import FileHashStore
from brain.state.vector_store import VectorStore

pytestmark = [pytest.mark.slow]


@pytest.fixture
def services(tmp_path):
    db_path = tmp_path / "state.db"
    run_migrations(db_path)
    vs = VectorStore(persist_dir=tmp_path / "chroma")
    fh = FileHashStore(db_path)
    el = EventLog(db_path)
    svc = IngestService(vs, fh, el)
    return svc, vs, fh


def _seed_vault(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "note1.md").write_text(
        "# Note One\n\nDecision: keep the ingest local-first for reliability.\n\n"
        "Action: verify the vector index after each rebuild.\n"
    )
    (b / "note2.md").write_text(
        "# Note Two\n\nProject Phoenix coordinates the platform release.\n\n"
        "Question: which schema changes need a compatibility window?\n"
    )
    return a, b


def _opts() -> IngestOptions:
    return IngestOptions(
        supported_extensions=(".md",),
        recursive=True,
        skip_hidden=True,
        incremental=True,
        force=False,
        max_chunk_size=400,
        overlap=40,
        continue_on_error=True,
    )


def test_ingest_batch_aggregates_per_path_summaries(services, tmp_path):
    svc, _, _ = services
    a, b = _seed_vault(tmp_path)

    report = svc.ingest_batch([a, b], _opts())
    assert isinstance(report, BatchReport)
    assert set(report.per_path) == {str(a), str(b)}
    assert report.summary.indexed_count == 2
    assert report.summary.total_chunks > 0
    assert sum(s.indexed_count for s in report.per_path.values()) == 2


def test_ingest_batch_dedupes_unchanged_files_on_second_pass(services, tmp_path):
    svc, vs, _ = services
    a, b = _seed_vault(tmp_path)

    svc.ingest_batch([a, b], _opts())
    first_count = vs.count()
    assert first_count > 0

    # Second pass: file_hash gate fires; nothing re-indexed.
    second = svc.ingest_batch([a, b], _opts())
    assert second.summary.indexed_count == 0
    assert second.summary.skipped_unchanged == 2
    assert vs.count() == first_count


def test_ingest_batch_records_missing_paths_as_errors(services, tmp_path):
    svc, _, _ = services
    a, _ = _seed_vault(tmp_path)
    bogus = tmp_path / "nonexistent_dir_xyz"
    report = svc.ingest_batch([a, bogus], _opts())
    assert any(err.get("path") == str(bogus) for err in report.errors)
    # The valid path was still ingested.
    assert report.summary.indexed_count == 1
