"""Habit data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass
class HabitPillar:
    """A named group of related habits (e.g. 'health', 'learning')."""

    name: str
    description: str = ""


@dataclass
class Habit:
    """A single trackable habit."""

    name: str
    pillar: str = "general"
    description: str = ""
    # Keywords in daily log that signal auto-completion (case-insensitive)
    auto_detect: list[str] = field(default_factory=list)
    # Whether the habit was completed today (populated at runtime)
    completed_today: bool = False
    # Date of last completion
    last_completed: date | None = None
