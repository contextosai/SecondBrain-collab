"""Thesis surface — deterministic top-theme fallback."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from brain.antahkarana.chitta.models import ChittaMemory
from brain.brief.thesis import _top_themes_from_text, surface_emerging_thesis


def test_top_themes_skips_stopwords_and_short_words():
    themes = _top_themes_from_text(
        "this that data type that with which platform platform launch launch launch"
    )
    assert "platform" in themes
    assert "launch" in themes
    assert "data" not in themes  # excluded by stop list
    assert "this" not in themes


class _FakeEventLog:
    def __init__(self, events: list[dict]) -> None:
        self._events = events

    def get_recent_events(self, limit: int = 200, event_type=None):
        return list(self._events)


class _FakeChittaStore:
    def __init__(self, memories: list[ChittaMemory]) -> None:
        self._memories = memories

    def recall(self, query: str = "", top_k: int = 80, store_types=None, **_kw):
        return list(self._memories)


def test_surface_emerging_thesis_deterministic_uses_event_corpus():
    now = datetime.now(timezone.utc)
    events = [
        {
            "event_type": "ingest",
            "timestamp": now.isoformat(),
            "payload": {"content": "platform platform launch launch readiness"},
        },
        {
            "event_type": "answer",
            "timestamp": now.isoformat(),
            "payload": {"text": "platform launch readiness review notes"},
        },
    ]
    out = surface_emerging_thesis(
        event_log=_FakeEventLog(events),
        chitta_store=None,
        window_days=7,
    )
    assert out.event_count == 2
    assert "platform" in out.top_themes or "launch" in out.top_themes
    assert out.thesis  # non-empty


def test_surface_emerging_thesis_filters_old_events():
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    events = [
        {"event_type": "ingest", "timestamp": old, "payload": {"content": "old"}},
    ]
    out = surface_emerging_thesis(
        event_log=_FakeEventLog(events),
        chitta_store=None,
        window_days=7,
    )
    assert out.event_count == 0


def test_surface_emerging_thesis_with_no_signals():
    out = surface_emerging_thesis(
        event_log=_FakeEventLog([]),
        chitta_store=None,
        window_days=7,
    )
    assert out.thesis  # falls back to "no dominant theme..."
    assert out.event_count == 0
