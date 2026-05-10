"""Sabha layer — data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class AgentVote:
    """A vote cast by an internal advisory agent."""

    role: str
    approve: bool
    reason: str = ""
    confidence: float = 0.5


@dataclass
class DissentRecord:
    """A record of dissent from a voting agent."""

    role: str
    reason: str
    timestamp: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )


@dataclass
class SabhaVerdict:
    """Aggregate verdict from the Sabha consensus deliberation."""

    approved: bool
    votes: dict[str, AgentVote] = field(default_factory=dict)
    dissents: list[DissentRecord] = field(default_factory=list)
    consensus_score: float = 0.0
    debate: dict = field(default_factory=dict)
