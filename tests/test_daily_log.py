"""Tests for brain.daily.log.DailyLog."""

from __future__ import annotations

from datetime import date


def test_append_creates_file(tmp_path):
    from brain.daily.log import DailyLog

    log = DailyLog(tmp_path, date=date(2026, 4, 6))
    assert not log.exists()
    log.append("test", "Hello world")
    assert log.exists()
    assert log.path == tmp_path / "daily" / "2026-04-06.md"


def test_frontmatter_written_on_first_append(tmp_path):
    from brain.daily.log import DailyLog

    log = DailyLog(tmp_path, date=date(2026, 4, 6))
    log.append("note", "content")
    text = log.read()
    assert "---" in text
    assert "2026-04-06" in text


def test_multiple_appends(tmp_path):
    from brain.daily.log import DailyLog

    log = DailyLog(tmp_path, date=date(2026, 4, 6))
    log.append("a", "First section")
    log.append("b", "Second section")
    text = log.read()
    assert "First section" in text
    assert "Second section" in text
    assert "## a [" in text
    assert "## b [" in text


def test_read_empty_when_no_file(tmp_path):
    from brain.daily.log import DailyLog

    log = DailyLog(tmp_path, date=date(2026, 4, 1))
    assert log.read() == ""


def test_replace_section_replaces_existing(tmp_path):
    from brain.daily.log import DailyLog

    log = DailyLog(tmp_path, date=date(2026, 4, 6))
    log.append("heartbeat", "old content")
    log.replace_section("heartbeat", "new content")
    text = log.read()
    assert "new content" in text
    assert "old content" not in text


def test_replace_section_appends_if_missing(tmp_path):
    from brain.daily.log import DailyLog

    log = DailyLog(tmp_path, date=date(2026, 4, 6))
    log.append("other", "something")
    log.replace_section("heartbeat", "briefing")
    text = log.read()
    assert "briefing" in text


def test_daily_dir_created_automatically(tmp_path):
    from brain.daily.log import DailyLog

    log = DailyLog(tmp_path / "nested" / "vault", date=date(2026, 4, 6))
    log.append("x", "y")
    assert log.exists()
