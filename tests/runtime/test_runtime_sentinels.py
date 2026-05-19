"""Tests for brain.runtime.sentinels."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain.runtime.sentinels import (
    DND,
    PAUSE,
    PRESENTER,
    Sentinel,
    any_active,
    clear_sentinel,
    is_active,
    list_sentinels,
    read_sentinel,
    sentinel_path,
    set_sentinel,
)


def test_set_creates_file(tmp_path: Path) -> None:
    s = set_sentinel(tmp_path, PAUSE, reason="demo")
    p = sentinel_path(tmp_path, PAUSE)
    assert p.exists()
    payload = json.loads(p.read_text())
    assert payload["name"] == PAUSE
    assert payload["reason"] == "demo"
    assert s.name == PAUSE


def test_clear_returns_true_when_present(tmp_path: Path) -> None:
    set_sentinel(tmp_path, PAUSE)
    assert clear_sentinel(tmp_path, PAUSE) is True
    assert sentinel_path(tmp_path, PAUSE).exists() is False


def test_clear_returns_false_when_absent(tmp_path: Path) -> None:
    assert clear_sentinel(tmp_path, "ghost") is False


def test_read_returns_none_when_absent(tmp_path: Path) -> None:
    assert read_sentinel(tmp_path, "ghost") is None


def test_is_active_reflects_presence(tmp_path: Path) -> None:
    assert is_active(tmp_path, PAUSE) is False
    set_sentinel(tmp_path, PAUSE)
    assert is_active(tmp_path, PAUSE) is True


def test_duration_seconds_sets_until(tmp_path: Path) -> None:
    s = set_sentinel(tmp_path, PAUSE, duration_seconds=60)
    assert s.until is not None
    deadline = datetime.fromisoformat(s.until)
    # Within a few seconds of "now + 60s".
    diff = deadline - datetime.now(timezone.utc)
    assert 30 < diff.total_seconds() < 120


def test_expired_sentinel_auto_clears(tmp_path: Path) -> None:
    past = datetime.now(timezone.utc) - timedelta(seconds=60)
    set_sentinel(tmp_path, PAUSE, until=past)
    assert read_sentinel(tmp_path, PAUSE) is None
    # File should have been removed by the self-healing reader.
    assert sentinel_path(tmp_path, PAUSE).exists() is False


def test_corrupted_json_returns_none(tmp_path: Path) -> None:
    p = sentinel_path(tmp_path, PAUSE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{ bad", encoding="utf-8")
    assert read_sentinel(tmp_path, PAUSE) is None


def test_list_returns_only_live(tmp_path: Path) -> None:
    set_sentinel(tmp_path, PAUSE)
    set_sentinel(tmp_path, DND)
    set_sentinel(tmp_path, PRESENTER, until=datetime.now(timezone.utc) - timedelta(seconds=1))
    names = sorted(s.name for s in list_sentinels(tmp_path))
    assert names == [DND, PAUSE]


def test_any_active_returns_first_match(tmp_path: Path) -> None:
    set_sentinel(tmp_path, DND)
    found = any_active(tmp_path, [PAUSE, DND, PRESENTER])
    assert found == DND


def test_any_active_returns_none_when_none(tmp_path: Path) -> None:
    assert any_active(tmp_path, [PAUSE, DND]) is None


def test_sentinel_name_normalized(tmp_path: Path) -> None:
    s = set_sentinel(tmp_path, "  Demo Mode  ")
    assert s.name == "demo-mode"
    assert is_active(tmp_path, "demo-mode")
    assert is_active(tmp_path, "Demo Mode")


def test_set_uses_until_when_both_given(tmp_path: Path) -> None:
    deadline = datetime.now(timezone.utc) + timedelta(seconds=600)
    s = set_sentinel(tmp_path, PAUSE, duration_seconds=5, until=deadline)
    assert s.until == deadline.isoformat()


def test_sentinel_from_dict_roundtrip() -> None:
    payload = {
        "name": "pause",
        "reason": "demo",
        "until": "",
        "set_by": "hostA",
        "set_at": "2026-05-18T00:00:00+00:00",
    }
    s = Sentinel.from_dict(payload)
    assert s.name == "pause"
    assert s.reason == "demo"
    assert s.set_by == "hostA"
