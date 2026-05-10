"""HabitsTracker — reads HABITS.md, checks completion, marks habits done."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from brain.habits.models import Habit, HabitPillar

logger = logging.getLogger(__name__)

_HABITS_MD = "HABITS.md"


class HabitsTracker:
    """Reads vault/HABITS.md and tracks daily habit completion.

    HABITS.md frontmatter format::

        ---
        pillars:
          - name: health
            description: Physical and mental wellbeing
          - name: learning
        habits:
          - name: Exercise
            pillar: health
            description: At least 20 minutes of movement
            auto_detect:
              - workout
              - ran
              - gym
              - walked
          - name: Read
            pillar: learning
            auto_detect:
              - read
              - reading
        ---
    """

    def __init__(self, vault_root: Path | str) -> None:
        self._vault_root = Path(vault_root)
        self._habits: list[Habit] = []
        self._pillars: list[HabitPillar] = []
        self._loaded = False

    def load(self) -> "HabitsTracker":
        """Load habits from vault/HABITS.md. Returns self for chaining."""
        path = self._vault_root / _HABITS_MD
        if not path.exists():
            logger.debug("vault/HABITS.md not found")
            self._loaded = True
            return self

        try:
            import frontmatter

            post = frontmatter.load(str(path))
            data = post.metadata

            self._pillars = [
                HabitPillar(name=p.get("name", ""), description=p.get("description", ""))
                for p in data.get("pillars", [])
                if isinstance(p, dict)
            ]

            self._habits = []
            for h in data.get("habits", []):
                if not isinstance(h, dict) or not h.get("name"):
                    continue
                self._habits.append(
                    Habit(
                        name=h["name"],
                        pillar=h.get("pillar", "general"),
                        description=h.get("description", ""),
                        auto_detect=[str(kw) for kw in h.get("auto_detect", [])],
                    )
                )
        except Exception as exc:
            logger.warning("Failed to load vault/HABITS.md: %s", exc)

        self._loaded = True
        return self

    def habits(self) -> list[Habit]:
        if not self._loaded:
            self.load()
        return list(self._habits)

    def pillars(self) -> list[HabitPillar]:
        if not self._loaded:
            self.load()
        return list(self._pillars)

    def check_today(self, daily_log_text: str = "") -> list[Habit]:
        """Populate completed_today on each habit based on daily log content.

        Also checks for a manually-added "✓ <habit_name>" completion marker.
        """
        if not self._loaded:
            self.load()

        text_lower = daily_log_text.lower()
        today = datetime.now(timezone.utc).date()

        for habit in self._habits:
            # Check auto-detect keywords
            auto_done = any(kw.lower() in text_lower for kw in habit.auto_detect)
            # Check explicit manual completion marker
            manual_marker = f"habit-complete: {habit.name.lower()}"
            manual_done = manual_marker in text_lower
            habit.completed_today = auto_done or manual_done
            if habit.completed_today:
                habit.last_completed = today

        return list(self._habits)

    def mark_complete(self, habit_name: str) -> bool:
        """Mark a habit as complete by appending a marker to today's daily log.

        Returns True if the habit was found and marked.
        """
        if not self._loaded:
            self.load()

        matched = next((h for h in self._habits if h.name.lower() == habit_name.lower()), None)
        if matched is None:
            return False

        from brain.daily.log import DailyLog

        log = DailyLog(self._vault_root)
        ts = datetime.now(timezone.utc).strftime("%H:%M")
        log.append("habits", f"habit-complete: {matched.name.lower()}  # marked at {ts}")
        matched.completed_today = True
        matched.last_completed = datetime.now(timezone.utc).date()
        return True

    def completion_summary(self, daily_log_text: str = "") -> dict:
        """Return a summary dict for use in briefings."""
        habits = self.check_today(daily_log_text)
        total = len(habits)
        done = sum(1 for h in habits if h.completed_today)
        return {
            "total": total,
            "completed": done,
            "pending": total - done,
            "rate": round(done / total, 2) if total else 1.0,
            "habits": [
                {
                    "name": h.name,
                    "pillar": h.pillar,
                    "done": h.completed_today,
                }
                for h in habits
            ],
        }
