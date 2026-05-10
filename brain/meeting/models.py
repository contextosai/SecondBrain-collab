"""Data models for the MeetingCopilotAgent."""

from __future__ import annotations

from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


class Priority(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ActionItem(BaseModel):
    """A single extracted action item from a meeting transcript."""

    item_id: str = Field(default_factory=lambda: f"ai_{uuid4().hex[:8]}")
    description: str
    owner: str = ""
    owner_person_id: str | None = None
    owner_resolution_confidence: float | None = None
    unresolved_owner: bool = False
    due_date: str = ""
    priority: Priority = Priority.MEDIUM
    follow_up_at: str = ""
    extraction_mode: str = "rules"
    extraction_confidence: float | None = None
    commitment_keywords: list[str] = Field(default_factory=list)
    evidence_text: str = ""  # verbatim excerpt that produced this item


class MeetingRisk(BaseModel):
    """A risk identified from the meeting transcript."""

    risk_id: str = Field(default_factory=lambda: f"risk_{uuid4().hex[:8]}")
    description: str
    level: RiskLevel = RiskLevel.MEDIUM
    mitigation_hint: str = ""
    evidence_text: str = ""


class MeetingFollowUp(BaseModel):
    """A follow-up discussion item that needs scheduling."""

    topic: str
    requested_by: str = ""
    suggested_format: str = ""  # e.g. "async thread" | "30-min sync"


class MeetingInput(BaseModel):
    """Input envelope for MeetingCopilotAgent."""

    meeting_id: str = Field(default_factory=lambda: f"mtg_{uuid4().hex[:12]}")
    transcript: str = Field(min_length=1)
    meeting_title: str = ""
    participants: list[str] = Field(default_factory=list)
    date_hint: str = ""  # ISO date if known (e.g. "2026-02-28")
    context: dict[str, Any] = Field(default_factory=dict)


class MeetingOutput(BaseModel):
    """Structured output of MeetingCopilotAgent."""

    meeting_id: str
    meeting_title: str = ""

    # Core outputs
    action_items: list[ActionItem] = Field(default_factory=list)
    risks: list[MeetingRisk] = Field(default_factory=list)
    follow_ups: list[MeetingFollowUp] = Field(default_factory=list)

    # Summary
    summary: str = ""
    participants_detected: list[str] = Field(default_factory=list)
    decision_records: list[dict[str, Any]] = Field(default_factory=list)

    # Provenance
    trace_id: str = ""
    run_id: str = ""
    latency_ms: float = 0.0
    context_packs_used: list[str] = Field(default_factory=list)
    tool_calls_made: int = 0

    def action_count(self) -> int:
        return len(self.action_items)

    def risk_count(self) -> int:
        return len(self.risks)

    def has_critical_actions(self) -> bool:
        return any(ai.priority == Priority.CRITICAL for ai in self.action_items)

    def owners(self) -> list[str]:
        return sorted({ai.owner for ai in self.action_items if ai.owner})
