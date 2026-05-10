"""Tests for chief-of-staff proactive note generation."""

from __future__ import annotations

from brain.config import get_settings
from brain.intelligence import ChiefOfStaff, ResearchQueueStore
from brain.state import EventLog, run_migrations


def _build_components() -> tuple[ChiefOfStaff, ResearchQueueStore]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    queue_store = ResearchQueueStore(settings.paths.db_path, event_log=event_log)
    chief = ChiefOfStaff(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        research_queue_store=queue_store,
        event_log=event_log,
    )
    return chief, queue_store


def test_chief_dry_run_reports_research_backlog_and_open_loops(test_env):
    paths = test_env
    chief, queue_store = _build_components()
    queue_store.enqueue(
        topic="oauth callback mismatch",
        query_text="investigate oauth callback mismatch",
        trigger_type="manual",
        trigger_text="manual backlog seed",
    )

    (paths["vault"] / "ops-notes.md").write_text(
        "# Ops\n\nTODO: resolve callback mismatch in staging\n",
        encoding="utf-8",
    )

    notes = chief.run(dry_run=True, limit=10)

    assert notes
    titles = [note.title for note in notes]
    assert any("research backlog" in title.lower() for title in titles)
    assert any("open loops" in title.lower() for title in titles)


def test_chief_run_persists_and_lists_notes(test_env):
    _ = test_env
    chief, queue_store = _build_components()
    queue_store.enqueue(
        topic="schema drift remediation",
        query_text="schema drift checklist",
        trigger_type="manual",
        trigger_text="manual backlog seed",
    )

    persisted = chief.run(dry_run=False, limit=5)
    assert persisted

    listed = chief.list_notes(status="active", limit=20)
    assert listed
    persisted_ids = {note.note_id for note in persisted}
    listed_ids = {note.note_id for note in listed}
    assert persisted_ids.issubset(listed_ids)
