"""Karma layer — data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class KarmaEntry:
    """A single action-outcome record in the Karma ledger."""

    action_id: str
    action_type: str  # "query", "decision", "ingestion", "tool_call"
    input_summary: str = ""
    output_summary: str = ""
    outcome: str = "unknown"  # "success", "failure", "partial", "unknown"
    confidence: float = 0.5
    user_feedback: str | None = None
    regret: bool = False
    lesson: str | None = None
    purified: bool = False
    trace_id: str = ""
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )


@dataclass
class KarmaNextAction:
    """A concrete follow-up action generated from a karma entry.

    These close the loop between reflection and doing — each regret or lesson
    can spawn a next-action that surfaces in daily workflows and open-loops.
    """

    id: str
    karma_id: str  # FK → karma_ledger.id
    description: str
    status: str = "pending"  # "pending", "done", "dismissed"
    due_date: str | None = None
    goal_id: str | None = None  # optional FK → sankalpa_goals.id
    source: str = "reflection"  # "reflection", "user", "regret"
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )
    completed_at: datetime | None = None
