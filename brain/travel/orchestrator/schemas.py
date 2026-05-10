"""Schemas for travel composition plans and execution reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class OrchestratorStep:
    step_id: str
    title: str
    tool_name: str
    read_only: bool = True
    side_effecting: bool = False
    requires_confirmation: bool = False
    inputs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "title": self.title,
            "tool_name": self.tool_name,
            "read_only": self.read_only,
            "side_effecting": self.side_effecting,
            "requires_confirmation": self.requires_confirmation,
            "inputs": dict(self.inputs),
        }


@dataclass(frozen=True)
class TravelCompositionPlan:
    plan_id: str
    intent_id: str
    steps: list[OrchestratorStep] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "intent_id": self.intent_id,
            "steps": [step.to_dict() for step in self.steps],
            "assumptions": list(self.assumptions),
        }


@dataclass(frozen=True)
class OrchestratorExecutionReport:
    plan_id: str
    status: str
    executed_steps: list[dict[str, Any]] = field(default_factory=list)
    blocked_steps: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "status": self.status,
            "executed_steps": [dict(item) for item in self.executed_steps],
            "blocked_steps": [dict(item) for item in self.blocked_steps],
        }
