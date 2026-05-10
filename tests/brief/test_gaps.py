"""Knowledge-gaps surface — open loops without wikilinks + recurring undecided topics."""

from __future__ import annotations

from pathlib import Path

from brain.brief.gaps import surface_knowledge_gaps


class _FakeEventLog:
    def __init__(self, events: list[dict]) -> None:
        self._events = events

    def get_recent_events(self, limit: int = 300, event_type=None):
        if event_type and event_type != "ingest":
            return []
        return list(self._events)


def test_ungrounded_open_loops_surface_as_gaps(tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "n.md"
    note.write_text(
        "OPENLOOP: figure out the migration cutover timing\n"
        "TODO: ask the [[grounded-topic]] question\n",
        encoding="utf-8",
    )

    # Bypass the decision catalog (depends on global runtime state).
    import brain.brief.gaps as mod

    monkeypatch.setattr(mod, "_WIKILINK_RE", mod._WIKILINK_RE)  # no-op, just ensures import path

    class _EmptyCatalog:
        def list(self, limit=200):
            return []

    monkeypatch.setattr(
        "brain.cli._factory.get_decision_catalog", lambda: _EmptyCatalog()
    )

    out = surface_knowledge_gaps(
        vault_dir=vault, event_log=_FakeEventLog([]), window_days=7, limit=5
    )
    topics = [g.topic for g in out]
    # The ungrounded TODO/OPENLOOP without any [[link]] should surface; the one
    # containing [[grounded-topic]] should not.
    assert any("migration cutover" in t for t in topics)
    assert not any("grounded-topic" in t for t in topics)


def test_recurring_topic_surfaces_when_no_decision(tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()

    class _EmptyCatalog:
        def list(self, limit=200):
            return []

    monkeypatch.setattr(
        "brain.cli._factory.get_decision_catalog", lambda: _EmptyCatalog()
    )

    events = [
        {
            "event_type": "ingest",
            "payload": {"text": "lakehouse migration plan and lakehouse rollout"},
        },
        {
            "event_type": "ingest",
            "payload": {"text": "lakehouse readiness review for downstream consumers"},
        },
        {
            "event_type": "ingest",
            "payload": {"text": "lakehouse cutover dependencies for downstream"},
        },
    ]
    out = surface_knowledge_gaps(
        vault_dir=vault, event_log=_FakeEventLog(events), window_days=7, limit=5
    )
    topics = [g.topic for g in out]
    assert "lakehouse" in topics
