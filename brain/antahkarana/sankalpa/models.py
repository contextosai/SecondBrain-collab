"""Sankalpa layer — data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class Goal:
    """A single goal tracked by the Sankalpa registry."""

    id: str
    title: str
    parent_id: str | None = None
    status: str = "active"  # "active", "paused", "completed", "abandoned"
    priority: float = 0.5
    deadline: str | None = None
    success_criteria: list[str] = field(default_factory=list)
    progress: float = 0.0
    related_projects: list[str] = field(default_factory=list)
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )
    updated_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )
