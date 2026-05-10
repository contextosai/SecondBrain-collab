"""Typed data models for the intelligence subsystem."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Insight:
    insight_id: str
    status: str
    insight_type: str
    title: str
    content: str
    content_hash: str
    importance: float = 0.5
    source_episode_ids: list[str] = field(default_factory=list)
    source_memory_ids: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "insight_id": self.insight_id,
            "status": self.status,
            "insight_type": self.insight_type,
            "title": self.title,
            "content": self.content,
            "content_hash": self.content_hash,
            "importance": self.importance,
            "source_episode_ids": list(self.source_episode_ids),
            "source_memory_ids": list(self.source_memory_ids),
            "entities": list(self.entities),
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class FeedbackRecord:
    feedback_id: str
    feedback_type: str
    context_summary: str
    correction: str
    session_id: str | None = None
    turn_id: str | None = None
    original_response: str = ""
    applied: bool = False
    strategy_adjustment: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "feedback_id": self.feedback_id,
            "feedback_type": self.feedback_type,
            "context_summary": self.context_summary,
            "correction": self.correction,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "original_response": self.original_response,
            "applied": self.applied,
            "strategy_adjustment": self.strategy_adjustment,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class DreamReport:
    dry_run: bool
    lookback_days: int
    proposed: list[Insight] = field(default_factory=list)
    created_ids: list[str] = field(default_factory=list)
    dedup_hits: int = 0
    promoted_to_ltm: int = 0
    method: str = "heuristic"
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "lookback_days": self.lookback_days,
            "proposed": [i.to_dict() for i in self.proposed],
            "created_ids": list(self.created_ids),
            "dedup_hits": self.dedup_hits,
            "promoted_to_ltm": self.promoted_to_ltm,
            "method": self.method,
            "diagnostics": dict(self.diagnostics),
        }


@dataclass(frozen=True)
class StrategyAdjustment:
    feedback_id: str
    rule: str
    scope: str = "global"
    confidence: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "feedback_id": self.feedback_id,
            "rule": self.rule,
            "scope": self.scope,
            "confidence": self.confidence,
        }
