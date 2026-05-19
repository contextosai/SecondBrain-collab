"""Tests for brain.habits.tracker.HabitsTracker."""

from __future__ import annotations

from pathlib import Path


def _write_habits_md(vault: Path, content: str) -> None:
    path = vault / "HABITS.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


_HABITS_CONTENT = """\
---
pillars:
  - name: health
    description: Physical wellbeing
  - name: learning
habits:
  - name: Exercise
    pillar: health
    auto_detect:
      - workout
      - ran
  - name: Read
    pillar: learning
    auto_detect:
      - read
---

# My Habits
"""


def test_load_habits(tmp_path):
    from brain.habits.tracker import HabitsTracker

    _write_habits_md(tmp_path, _HABITS_CONTENT)
    tracker = HabitsTracker(tmp_path)
    tracker.load()
    habits = tracker.habits()
    assert len(habits) == 2
    names = {h.name for h in habits}
    assert "Exercise" in names
    assert "Read" in names


def test_load_pillars(tmp_path):
    from brain.habits.tracker import HabitsTracker

    _write_habits_md(tmp_path, _HABITS_CONTENT)
    tracker = HabitsTracker(tmp_path)
    tracker.load()
    pillars = tracker.pillars()
    assert len(pillars) == 2
    assert any(p.name == "health" for p in pillars)


def test_auto_detect_completion(tmp_path):
    from brain.habits.tracker import HabitsTracker

    _write_habits_md(tmp_path, _HABITS_CONTENT)
    tracker = HabitsTracker(tmp_path)
    daily_text = "Today I went for a ran in the park and read a book."
    habits = tracker.check_today(daily_text)
    by_name = {h.name: h for h in habits}
    assert by_name["Exercise"].completed_today is True
    assert by_name["Read"].completed_today is True


def test_not_completed_when_no_keyword(tmp_path):
    from brain.habits.tracker import HabitsTracker

    _write_habits_md(tmp_path, _HABITS_CONTENT)
    tracker = HabitsTracker(tmp_path)
    habits = tracker.check_today("Had coffee and watched TV.")
    by_name = {h.name: h for h in habits}
    assert by_name["Exercise"].completed_today is False
    assert by_name["Read"].completed_today is False


def test_mark_complete_writes_log(tmp_path):
    from brain.habits.tracker import HabitsTracker

    _write_habits_md(tmp_path, _HABITS_CONTENT)
    tracker = HabitsTracker(tmp_path)
    result = tracker.mark_complete("Exercise")
    assert result is True
    log_path = tmp_path / "daily"
    assert any(log_path.glob("*.md"))
    log_text = list(log_path.glob("*.md"))[0].read_text()
    assert "habit-complete: exercise" in log_text.lower()


def test_mark_complete_unknown_habit(tmp_path):
    from brain.habits.tracker import HabitsTracker

    _write_habits_md(tmp_path, _HABITS_CONTENT)
    tracker = HabitsTracker(tmp_path)
    result = tracker.mark_complete("FlyToMoon")
    assert result is False


def test_completion_summary(tmp_path):
    from brain.habits.tracker import HabitsTracker

    _write_habits_md(tmp_path, _HABITS_CONTENT)
    tracker = HabitsTracker(tmp_path)
    summary = tracker.completion_summary("Today I ran 5km.")
    assert summary["total"] == 2
    assert summary["completed"] == 1
    assert summary["pending"] == 1


def test_no_habits_file_returns_empty(tmp_path):
    from brain.habits.tracker import HabitsTracker

    tracker = HabitsTracker(tmp_path)
    tracker.load()
    assert tracker.habits() == []


def test_manual_completion_marker(tmp_path):
    from brain.habits.tracker import HabitsTracker

    _write_habits_md(tmp_path, _HABITS_CONTENT)
    tracker = HabitsTracker(tmp_path)
    # Simulate a manually-appended marker in the daily log
    daily_text = "habit-complete: exercise  # marked at 09:00"
    habits = tracker.check_today(daily_text)
    by_name = {h.name: h for h in habits}
    assert by_name["Exercise"].completed_today is True
