"""Tests for brain.runtime.owner_activity."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain.runtime.owner_activity import (
    channel_path,
    is_active_within,
    last_path,
    list_channels,
    read_channel,
    read_last,
    record_activity,
    seconds_since_last,
)


def test_record_writes_both_files(tmp_path: Path) -> None:
    record_activity(tmp_path, "cli", summary="ran sb pack")
    assert last_path(tmp_path).exists()
    assert channel_path(tmp_path, "cli").exists()


def test_read_last_returns_latest_record(tmp_path: Path) -> None:
    record_activity(tmp_path, "cli", summary="A", ts=datetime(2026, 5, 18, tzinfo=timezone.utc))
    record_activity(tmp_path, "voice", summary="B")
    last = read_last(tmp_path)
    assert last is not None
    # `last` always reflects the most-recent write across all channels.
    assert last.channel == "voice"


def test_read_channel_returns_only_that_channel(tmp_path: Path) -> None:
    record_activity(tmp_path, "cli", summary="A")
    record_activity(tmp_path, "voice", summary="B")
    cli = read_channel(tmp_path, "cli")
    voice = read_channel(tmp_path, "voice")
    assert cli is not None and cli.summary == "A"
    assert voice is not None and voice.summary == "B"


def test_read_channel_returns_none_when_absent(tmp_path: Path) -> None:
    assert read_channel(tmp_path, "ghost") is None


def test_channel_name_is_sanitized(tmp_path: Path) -> None:
    record_activity(tmp_path, "Discord/#general!")
    fetched = read_channel(tmp_path, "Discord/#general!")
    assert fetched is not None
    assert fetched.channel == "Discord-general"


def test_list_channels_returns_newest_first(tmp_path: Path) -> None:
    record_activity(tmp_path, "cli", ts=datetime(2026, 5, 18, tzinfo=timezone.utc))
    record_activity(tmp_path, "voice", ts=datetime(2026, 5, 19, tzinfo=timezone.utc))
    channels = list_channels(tmp_path)
    assert [r.channel for r in channels] == ["voice", "cli"]


def test_list_channels_empty(tmp_path: Path) -> None:
    assert list_channels(tmp_path) == []


def test_seconds_since_last_returns_age(tmp_path: Path) -> None:
    record_activity(tmp_path, "cli")
    age = seconds_since_last(tmp_path)
    assert age is not None
    assert age >= 0


def test_seconds_since_last_returns_none_when_no_activity(tmp_path: Path) -> None:
    assert seconds_since_last(tmp_path) is None


def test_seconds_since_last_per_channel(tmp_path: Path) -> None:
    record_activity(tmp_path, "cli")
    # No record for "voice" yet.
    assert seconds_since_last(tmp_path, "voice") is None


def test_is_active_within_true_for_fresh(tmp_path: Path) -> None:
    record_activity(tmp_path, "cli")
    assert is_active_within(tmp_path, 60) is True


def test_is_active_within_false_for_old(tmp_path: Path) -> None:
    past = datetime.now(timezone.utc) - timedelta(hours=2)
    record_activity(tmp_path, "cli", ts=past)
    assert is_active_within(tmp_path, 60) is False


def test_is_active_within_false_when_no_record(tmp_path: Path) -> None:
    assert is_active_within(tmp_path, 60) is False


def test_corrupted_file_returns_none(tmp_path: Path) -> None:
    path = last_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ bad", encoding="utf-8")
    assert read_last(tmp_path) is None


def test_metadata_round_trip(tmp_path: Path) -> None:
    record_activity(tmp_path, "cli", metadata={"command": "sb pack"})
    fetched = read_last(tmp_path)
    assert fetched is not None
    assert fetched.metadata == {"command": "sb pack"}


def test_record_activity_returns_record(tmp_path: Path) -> None:
    rec = record_activity(tmp_path, "cli", summary="hello")
    assert rec.channel == "cli"
    assert rec.summary == "hello"
    assert rec.ts


def test_seconds_since_last_uses_explicit_now(tmp_path: Path) -> None:
    past = datetime.now(timezone.utc) - timedelta(seconds=300)
    record_activity(tmp_path, "cli", ts=past)
    age = seconds_since_last(tmp_path, now=time.time())
    assert age is not None
    assert age >= 250
