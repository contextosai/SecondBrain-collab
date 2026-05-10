"""Schemas for travel consideration/decision records."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DecisionCandidate:
    candidate_id: str
    score: float
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "score": round(float(self.score), 4),
            "attrs": dict(self.attrs),
        }


@dataclass(frozen=True)
class TravelDecisionRecord:
    decision_id: str
    decision_type: str
    intent_id: str
    context_features: list[str] = field(default_factory=list)
    candidates: list[DecisionCandidate] = field(default_factory=list)
    chosen: list[str] = field(default_factory=list)
    rationale: dict[str, list[str]] = field(default_factory=dict)
    policy: dict[str, Any] = field(default_factory=dict)
    experiment: dict[str, str] = field(default_factory=dict)
    timestamp: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "decision_type": self.decision_type,
            "intent_id": self.intent_id,
            "context_features": list(self.context_features),
            "candidates": [c.to_dict() for c in self.candidates],
            "chosen": list(self.chosen),
            "rationale": {k: list(v) for k, v in self.rationale.items()},
            "policy": dict(self.policy),
            "experiment": dict(self.experiment),
            "timestamp": self.timestamp,
        }
