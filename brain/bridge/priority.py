"""Task priority enum + per-source defaults.

Three tiers — sortable as strings so filenames embedding the priority
naturally order high-priority first via ``sorted()``:

    urgent < normal < low  (lex order chosen so urgent wins)

We use numeric prefixes (``0-urgent``, ``1-normal``, ``2-low``) in
filenames so glob+sort yields the right order without needing to parse
JSON contents to schedule.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional


class TaskPriority(str, Enum):
    URGENT = "urgent"
    NORMAL = "normal"
    LOW = "low"

    @property
    def sort_prefix(self) -> str:
        """Filename prefix that sorts URGENT < NORMAL < LOW lexically."""
        return _SORT_PREFIX[self]

    @classmethod
    def parse(cls, value: Optional[str], default: "TaskPriority" = None) -> "TaskPriority":
        """Lenient parser — unknown values fall back to ``default`` or NORMAL."""
        if value is None:
            return default or cls.NORMAL
        norm = str(value).strip().lower()
        for member in cls:
            if member.value == norm:
                return member
        return default or cls.NORMAL


_SORT_PREFIX: dict[TaskPriority, str] = {
    TaskPriority.URGENT: "0-urgent",
    TaskPriority.NORMAL: "1-normal",
    TaskPriority.LOW: "2-low",
}


# Map of canonical source labels → default priority. Callers may override
# explicitly on submit; this just provides sensible defaults when the
# source channel is the only thing the submitter knows.
_SOURCE_DEFAULTS: dict[str, TaskPriority] = {
    "voice": TaskPriority.URGENT,
    "phone": TaskPriority.URGENT,
    "chat": TaskPriority.NORMAL,
    "cli": TaskPriority.NORMAL,
    "http": TaskPriority.NORMAL,
    "owner_dm": TaskPriority.NORMAL,
    "alert": TaskPriority.URGENT,
    "cron": TaskPriority.LOW,
    "health": TaskPriority.LOW,
    "friction": TaskPriority.LOW,
    "team_dm": TaskPriority.LOW,
    "other_dm": TaskPriority.LOW,
}


def default_priority_for_source(source: str) -> TaskPriority:
    """Return the default priority for a known source label.

    Unknown sources default to ``NORMAL`` (fail-open: a new bridge can
    submit before its source name is registered without losing work).
    """
    return _SOURCE_DEFAULTS.get(str(source).strip().lower(), TaskPriority.NORMAL)
