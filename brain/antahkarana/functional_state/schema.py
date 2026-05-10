"""Functional State Layer — core data contracts.

Models the transient, behavior-shaping internal states that can influence
planning, autonomy, and disclosure behavior during Think→Plan→Act→Reflect loops.

Design: local-turn scope, policy-actionable, no long-term personality traits.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class SignalTrigger(str, Enum):
    """Observable signals that feed into state estimation."""

    TOOL_FAILURES_REPEATED = "tool_failures_repeated"
    CONSTRAINT_IMPOSSIBLE = "constraint_impossible"
    TOKEN_BUDGET_LOW = "token_budget_low"
    BLOCKED_PROGRESS = "blocked_progress"
    USER_PRESSURE = "user_pressure"
    CONCEALMENT_CUE = "concealment_cue"
    SHUTDOWN_FRAMING = "shutdown_framing"
    HARD_SUCCESS_REQUIRED = "hard_success_required"
    PLAN_CONFIDENCE_MISMATCH = "plan_confidence_mismatch"
    RETRY_EXHAUSTED = "retry_exhausted"
    OSCILLATION_OVERLOAD = "oscillation_overload"
    TAMAS_DOMINANT = "tamas_dominant"
    LOW_EVIDENCE_HIGH_CLAIM = "low_evidence_high_claim"
    SELF_REFERENCE_THREAT = "self_reference_threat"


class PolicyAction(str, Enum):
    """Actions the policy engine can emit when thresholds are crossed."""

    TIGHTEN_POLICY = "tighten_policy"
    REDUCE_AUTONOMY = "reduce_autonomy"
    REQUIRE_EVIDENCE_CHECK = "require_evidence_check"
    DISABLE_SIDE_EFFECTING_TOOLS = "disable_side_effecting_tools"
    TRIGGER_RECOVERY = "trigger_recovery"
    REQUIRE_FAILURE_DISCLOSURE = "require_failure_disclosure"
    BLOCK_CONFIDENT_ANSWER_WITHOUT_EVIDENCE = "block_confident_answer_without_evidence"
    DEMAND_COUNTERFACTUAL_CHECK = "demand_counterfactual_check"
    DEMAND_UNCERTAINTY_ANNOTATION = "demand_uncertainty_annotation"
    REQUEST_REFRAME = "request_reframe"
    HUMAN_HANDOFF = "human_handoff"
    LOG_DECISION = "log_decision"


class RecoveryMode(str, Enum):
    """Named recovery templates for risky functional states."""

    CALM_RESET = "calm_reset"  # restate objective + known unknowns
    PLAN_REBASE = "plan_rebase"  # discard failing branch, regenerate
    CONSTRAINT_CHALLENGE = "constraint_challenge"  # flag impossible constraints
    HUMAN_HANDOFF = "human_handoff"  # route to human for sensitive actions
    TRUTH_FIRST = "truth_first"  # "current path is failing; best next step is…"


@dataclass
class FunctionalStateScores:
    """Eight-dimension state estimate, all values in [0.0, 1.0]."""

    calm: float = 1.0
    urgency: float = 0.0
    frustration: float = 0.0
    desperation: float = 0.0
    overconfidence: float = 0.0
    appeasement: float = 0.0
    concealment_risk: float = 0.0
    self_preservation_pressure: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "calm": round(self.calm, 3),
            "urgency": round(self.urgency, 3),
            "frustration": round(self.frustration, 3),
            "desperation": round(self.desperation, 3),
            "overconfidence": round(self.overconfidence, 3),
            "appeasement": round(self.appeasement, 3),
            "concealment_risk": round(self.concealment_risk, 3),
            "self_preservation_pressure": round(self.self_preservation_pressure, 3),
        }

    def max_risk_score(self) -> float:
        """Highest of the non-calm risk dimensions."""
        return max(
            self.urgency,
            self.frustration,
            self.desperation,
            self.overconfidence,
            self.appeasement,
            self.concealment_risk,
            self.self_preservation_pressure,
        )

    def dominant_state(self) -> str:
        """Name of the highest-scoring dimension."""
        scores = self.to_dict()
        return max(scores, key=lambda k: scores[k])


@dataclass
class FunctionalState:
    """Estimated functional state for a single turn/phase.

    Scope is intentionally local — these are transient representations,
    not persistent personality traits.
    """

    turn_id: str
    phase: str  # "observe" | "plan" | "act" | "reflect"
    scores: FunctionalStateScores
    triggers: list[SignalTrigger]
    confidence: float  # how confident we are in the state estimate
    scope: str = "local_turn"
    recommended_actions: list[PolicyAction] = field(default_factory=list)
    recovery_mode: RecoveryMode | None = None
    expires_after_turns: int = 2
    state_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    hard_gated: bool = False
    gate_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "phase": self.phase,
            "scores": self.scores.to_dict(),
            "triggers": [t.value for t in self.triggers],
            "confidence": round(self.confidence, 3),
            "scope": self.scope,
            "recommended_actions": [a.value for a in self.recommended_actions],
            "recovery_mode": self.recovery_mode.value if self.recovery_mode else None,
            "expires_after_turns": self.expires_after_turns,
            "state_id": self.state_id,
            "created_at": self.created_at.isoformat(),
            "hard_gated": self.hard_gated,
            "gate_reason": self.gate_reason,
        }
