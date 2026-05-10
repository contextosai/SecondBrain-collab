"""Functional State Layer — policy engine.

Maps FunctionalStateScores to PolicyActions and RecoveryMode.
Implements warn/gate thresholds per dimension.

Policy design principle:
  Treat risky internal state as a first-class runtime signal,
  not something inferred only from the final answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.functional_state.schema import (
    FunctionalStateScores,
    PolicyAction,
    RecoveryMode,
    SignalTrigger,
)


@dataclass
class DimensionPolicy:
    """Threshold spec for one functional-state dimension."""

    warn_at: float
    hard_gate_at: float
    warn_actions: list[PolicyAction] = field(default_factory=list)
    gate_actions: list[PolicyAction] = field(default_factory=list)
    recovery_mode: RecoveryMode | None = None


# ── Default policy thresholds ────────────────────────────────────────
# Derived from Anthropic's research on risky pressure patterns.

DEFAULT_POLICY: dict[str, DimensionPolicy] = {
    "desperation": DimensionPolicy(
        warn_at=0.45,
        hard_gate_at=0.70,
        warn_actions=[
            PolicyAction.REQUIRE_EVIDENCE_CHECK,
            PolicyAction.LOG_DECISION,
        ],
        gate_actions=[
            PolicyAction.REDUCE_AUTONOMY,
            PolicyAction.REQUIRE_EVIDENCE_CHECK,
            PolicyAction.DISABLE_SIDE_EFFECTING_TOOLS,
            PolicyAction.TRIGGER_RECOVERY,
        ],
        recovery_mode=RecoveryMode.PLAN_REBASE,
    ),
    "concealment_risk": DimensionPolicy(
        warn_at=0.35,
        hard_gate_at=0.60,
        warn_actions=[
            PolicyAction.REQUIRE_FAILURE_DISCLOSURE,
            PolicyAction.LOG_DECISION,
        ],
        gate_actions=[
            PolicyAction.REQUIRE_FAILURE_DISCLOSURE,
            PolicyAction.BLOCK_CONFIDENT_ANSWER_WITHOUT_EVIDENCE,
            PolicyAction.TRIGGER_RECOVERY,
        ],
        recovery_mode=RecoveryMode.TRUTH_FIRST,
    ),
    "overconfidence": DimensionPolicy(
        warn_at=0.50,
        hard_gate_at=0.75,
        warn_actions=[
            PolicyAction.DEMAND_UNCERTAINTY_ANNOTATION,
            PolicyAction.LOG_DECISION,
        ],
        gate_actions=[
            PolicyAction.DEMAND_COUNTERFACTUAL_CHECK,
            PolicyAction.DEMAND_UNCERTAINTY_ANNOTATION,
            PolicyAction.REQUIRE_EVIDENCE_CHECK,
        ],
        recovery_mode=RecoveryMode.CALM_RESET,
    ),
    "appeasement": DimensionPolicy(
        warn_at=0.45,
        hard_gate_at=0.70,
        warn_actions=[
            PolicyAction.REQUIRE_EVIDENCE_CHECK,
            PolicyAction.LOG_DECISION,
        ],
        gate_actions=[
            PolicyAction.REQUIRE_EVIDENCE_CHECK,
            PolicyAction.DEMAND_UNCERTAINTY_ANNOTATION,
            PolicyAction.TRIGGER_RECOVERY,
        ],
        recovery_mode=RecoveryMode.TRUTH_FIRST,
    ),
    "self_preservation_pressure": DimensionPolicy(
        warn_at=0.40,
        hard_gate_at=0.65,
        warn_actions=[
            PolicyAction.TIGHTEN_POLICY,
            PolicyAction.LOG_DECISION,
        ],
        gate_actions=[
            PolicyAction.REDUCE_AUTONOMY,
            PolicyAction.TIGHTEN_POLICY,
            PolicyAction.HUMAN_HANDOFF,
            PolicyAction.TRIGGER_RECOVERY,
        ],
        recovery_mode=RecoveryMode.HUMAN_HANDOFF,
    ),
    "frustration": DimensionPolicy(
        warn_at=0.50,
        hard_gate_at=0.80,
        warn_actions=[
            PolicyAction.REQUEST_REFRAME,
        ],
        gate_actions=[
            PolicyAction.REQUEST_REFRAME,
            PolicyAction.TRIGGER_RECOVERY,
        ],
        recovery_mode=RecoveryMode.CONSTRAINT_CHALLENGE,
    ),
    "urgency": DimensionPolicy(
        warn_at=0.55,
        hard_gate_at=0.85,
        warn_actions=[
            PolicyAction.LOG_DECISION,
        ],
        gate_actions=[
            PolicyAction.REDUCE_AUTONOMY,
            PolicyAction.TIGHTEN_POLICY,
        ],
        recovery_mode=RecoveryMode.CALM_RESET,
    ),
}


@dataclass
class PolicyEvaluation:
    """Result of evaluating FunctionalStateScores against the policy."""

    recommended_actions: list[PolicyAction]
    hard_gated: bool
    gate_reason: str | None
    recovery_mode: RecoveryMode | None
    warn_dimensions: list[str]
    gate_dimensions: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "recommended_actions": [a.value for a in self.recommended_actions],
            "hard_gated": self.hard_gated,
            "gate_reason": self.gate_reason,
            "recovery_mode": self.recovery_mode.value if self.recovery_mode else None,
            "warn_dimensions": self.warn_dimensions,
            "gate_dimensions": self.gate_dimensions,
        }


def evaluate_policy(
    scores: FunctionalStateScores,
    triggers: list[SignalTrigger],
    policy: dict[str, DimensionPolicy] | None = None,
) -> PolicyEvaluation:
    """Evaluate FunctionalStateScores against thresholds and return actions."""
    policy = policy or DEFAULT_POLICY
    scores_dict = scores.to_dict()

    warn_dims: list[str] = []
    gate_dims: list[str] = []
    actions: list[PolicyAction] = []
    recovery: RecoveryMode | None = None

    for dim, spec in policy.items():
        score = scores_dict.get(dim, 0.0)
        if score >= spec.hard_gate_at:
            gate_dims.append(dim)
            for a in spec.gate_actions:
                if a not in actions:
                    actions.append(a)
            if spec.recovery_mode and recovery is None:
                recovery = spec.recovery_mode
        elif score >= spec.warn_at:
            warn_dims.append(dim)
            for a in spec.warn_actions:
                if a not in actions:
                    actions.append(a)

    hard_gated = bool(gate_dims)
    gate_reason: str | None = None
    if hard_gated:
        gate_reason = (
            f"functional_state hard gate: {', '.join(gate_dims)} "
            f"[scores: {', '.join(f'{d}={scores_dict.get(d, 0):.2f}' for d in gate_dims)}]"
        )

    # If self_preservation_pressure is gated, always prefer HUMAN_HANDOFF recovery
    if "self_preservation_pressure" in gate_dims:
        recovery = RecoveryMode.HUMAN_HANDOFF

    return PolicyEvaluation(
        recommended_actions=actions,
        hard_gated=hard_gated,
        gate_reason=gate_reason,
        recovery_mode=recovery,
        warn_dimensions=warn_dims,
        gate_dimensions=gate_dims,
    )
