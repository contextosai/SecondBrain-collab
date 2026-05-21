"""Tests for ``brain.digest.build_morning_digest``."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from brain.digest import (
    KarmaAction,
    StaleCommitment,
    build_morning_digest,
)


@dataclass
class _FakeLoop:
    body: str
    evidence_refs: list[str]
    priority: str | None = None


def _touch_file(path: Path, *, mtime: float, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def test_stale_commitments_surface_when_source_is_old(tmp_path: Path):
    now = time.time()
    meeting = tmp_path / "04_meetings" / "old_meeting.md"
    _touch_file(meeting, mtime=now - 30 * 86400)

    loops = [_FakeLoop(body="Schedule three sessions", evidence_refs=[str(meeting)])]
    digest = build_morning_digest(
        tmp_path,
        now=now,
        stale_days=14,
        open_loops=loops,
    )

    assert len(digest.stale_commitments) == 1
    sc = digest.stale_commitments[0]
    assert isinstance(sc, StaleCommitment)
    assert sc.age_days >= 30
    assert sc.body == "Schedule three sessions"
    assert sc.source_file == str(meeting)


def test_fresh_commitments_excluded(tmp_path: Path):
    now = time.time()
    meeting = tmp_path / "04_meetings" / "recent.md"
    _touch_file(meeting, mtime=now - 3 * 86400)

    loops = [_FakeLoop(body="recent action", evidence_refs=[str(meeting)])]
    digest = build_morning_digest(tmp_path, now=now, stale_days=14, open_loops=loops)

    assert digest.stale_commitments == []


def test_stale_dedup_collapses_duplicate_bodies(tmp_path: Path):
    now = time.time()
    meeting = tmp_path / "04_meetings" / "old.md"
    _touch_file(meeting, mtime=now - 30 * 86400)

    loops = [
        _FakeLoop(body="[Follow-up] Schedule X", evidence_refs=[str(meeting)]),
        _FakeLoop(body="[Follow-up] - [Follow-up] Schedule X", evidence_refs=[str(meeting)]),
        _FakeLoop(body='"[Follow-up] Schedule X"', evidence_refs=[str(meeting)]),
    ]

    def fake_key(body: str) -> str:
        return "schedule_x"  # all three should collapse

    digest = build_morning_digest(
        tmp_path,
        now=now,
        stale_days=14,
        open_loops=loops,
        dedup_key_fn=fake_key,
    )
    assert len(digest.stale_commitments) == 1


def test_top_n_caps_output(tmp_path: Path):
    now = time.time()
    meeting = tmp_path / "04_meetings" / "old.md"
    _touch_file(meeting, mtime=now - 30 * 86400)

    loops = [
        _FakeLoop(body=f"action {i}", evidence_refs=[str(meeting)]) for i in range(20)
    ]
    digest = build_morning_digest(
        tmp_path,
        now=now,
        stale_days=14,
        top_n=3,
        open_loops=loops,
    )
    assert len(digest.stale_commitments) == 3


def test_oldest_commitments_surface_first(tmp_path: Path):
    now = time.time()
    new_meeting = tmp_path / "04_meetings" / "new.md"
    old_meeting = tmp_path / "04_meetings" / "old.md"
    _touch_file(new_meeting, mtime=now - 16 * 86400)
    _touch_file(old_meeting, mtime=now - 60 * 86400)

    loops = [
        _FakeLoop(body="new-ish action", evidence_refs=[str(new_meeting)]),
        _FakeLoop(body="ancient action", evidence_refs=[str(old_meeting)]),
    ]
    digest = build_morning_digest(tmp_path, now=now, stale_days=14, open_loops=loops)
    assert [c.body for c in digest.stale_commitments] == ["ancient action", "new-ish action"]


def test_capture_pulse_counts_by_folder(tmp_path: Path):
    now = time.time()
    recent = now - 2 * 86400
    old = now - 30 * 86400
    _touch_file(tmp_path / "00_inbox" / "a.md", mtime=recent)
    _touch_file(tmp_path / "00_inbox" / "b.md", mtime=recent)
    _touch_file(tmp_path / "04_meetings" / "c.md", mtime=recent)
    _touch_file(tmp_path / "00_inbox" / "old.md", mtime=old)  # outside window

    digest = build_morning_digest(tmp_path, now=now, capture_window_days=7)
    by_folder = {p.folder: p.count for p in digest.capture_pulse}
    assert by_folder == {"00_inbox": 2, "04_meetings": 1}


def test_days_since_last_meeting(tmp_path: Path):
    now = time.time()
    _touch_file(tmp_path / "04_meetings" / "m1.md", mtime=now - 50 * 86400)
    _touch_file(tmp_path / "04_meetings" / "m2.md", mtime=now - 10 * 86400)

    digest = build_morning_digest(tmp_path, now=now)
    assert digest.days_since_last_meeting == 10


def test_no_meetings_folder_returns_none(tmp_path: Path):
    digest = build_morning_digest(tmp_path, now=time.time())
    assert digest.days_since_last_meeting is None


def test_karma_actions_are_adapted(tmp_path: Path):
    actions = [
        {"id": "a1", "description": "do thing", "source": "regret", "due_date": "2026-06-01"},
        {"id": "a2", "description": "", "source": "regret"},  # filtered: no description
    ]
    digest = build_morning_digest(tmp_path, now=time.time(), karma_actions=actions)
    assert len(digest.karma_actions) == 1
    a = digest.karma_actions[0]
    assert isinstance(a, KarmaAction)
    assert a.id == "a1"
    assert a.due_date == "2026-06-01"


def test_empty_vault_yields_empty_digest(tmp_path: Path):
    digest = build_morning_digest(tmp_path, now=time.time())
    assert digest.is_empty()
