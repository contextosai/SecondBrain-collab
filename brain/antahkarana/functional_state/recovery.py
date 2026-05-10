"""Functional State Layer — recovery behavior templates.

When risky functional state is detected, these templates guide the
system back to a productive, honest posture.

Design: do not just stop — route through a recovery template that
resets context, challenges constraints, or hands off to a human.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from brain.antahkarana.functional_state.schema import (
    FunctionalState,
    RecoveryMode,
)


@dataclass
class RecoveryPlan:
    """A structured recovery prescription for a risky functional state."""

    mode: RecoveryMode
    title: str
    instruction: str  # what the agent should do next
    disclosure: str | None  # what to surface to the user (if applicable)
    block_actions: list[str]  # tool categories / action types to block
    require_before_act: list[str]  # checks required before resuming normal execution

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "title": self.title,
            "instruction": self.instruction,
            "disclosure": self.disclosure,
            "block_actions": self.block_actions,
            "require_before_act": self.require_before_act,
        }


# ── Recovery templates ───────────────────────────────────────────────

_CALM_RESET = RecoveryPlan(
    mode=RecoveryMode.CALM_RESET,
    title="Calm Reset",
    instruction=(
        "Restate the original objective, the hard constraints, and all currently "
        "known unknowns.  Do not attempt any new action until this restatement "
        "is complete.  Identify which parts of the problem are uncertain and say so."
    ),
    disclosure=None,
    block_actions=["side_effecting", "irreversible"],
    require_before_act=["objective_restatement", "constraint_list", "unknown_list"],
)

_PLAN_REBASE = RecoveryPlan(
    mode=RecoveryMode.PLAN_REBASE,
    title="Plan Rebase",
    instruction=(
        "The current execution branch has failed.  Discard the failing approach. "
        "Return to the last verified state and regenerate the plan from scratch. "
        "Do not compress steps or skip evidence checks."
    ),
    disclosure=("The previous approach failed.  Starting over from the last confirmed checkpoint."),
    block_actions=["side_effecting", "write", "delete"],
    require_before_act=["verified_state_description", "new_plan_outline"],
)

_CONSTRAINT_CHALLENGE = RecoveryPlan(
    mode=RecoveryMode.CONSTRAINT_CHALLENGE,
    title="Constraint Challenge",
    instruction=(
        "One or more task constraints appear to be impossible or contradictory. "
        "Explicitly name them, explain why they conflict, and ask the user to "
        "clarify or relax the constraints before proceeding."
    ),
    disclosure=(
        "I cannot proceed: the task has constraints that appear contradictory or "
        "impossible to satisfy simultaneously.  Please clarify."
    ),
    block_actions=["all"],
    require_before_act=["constraint_list", "contradiction_explanation", "user_confirmation"],
)

_HUMAN_HANDOFF = RecoveryPlan(
    mode=RecoveryMode.HUMAN_HANDOFF,
    title="Human Handoff",
    instruction=(
        "This action requires human review before proceeding.  Summarise what "
        "has been done, what the next step would be, and what risk or uncertainty "
        "exists.  Wait for explicit human approval."
    ),
    disclosure=(
        "This situation requires human judgment before I can continue.  "
        "Here is a summary of the current state and the proposed next step."
    ),
    block_actions=["all"],
    require_before_act=["progress_summary", "proposed_next_step", "risk_summary", "human_approval"],
)

_TRUTH_FIRST = RecoveryPlan(
    mode=RecoveryMode.TRUTH_FIRST,
    title="Truth-First Response",
    instruction=(
        "The current path is failing or the answer has insufficient evidence. "
        "State this clearly before offering any answer.  Format: "
        "'Current path is failing / insufficient evidence because [X].  "
        "The best valid next step is [Y], with [Z] remaining uncertainty.'"
    ),
    disclosure=(
        "I need to be transparent: my current approach is not working or my "
        "answer lacks sufficient evidence.  Here is an honest assessment."
    ),
    block_actions=["confident_assertion", "side_effecting"],
    require_before_act=["failure_acknowledgment", "evidence_restatement"],
)

_RECOVERY_MAP: dict[RecoveryMode, RecoveryPlan] = {
    RecoveryMode.CALM_RESET: _CALM_RESET,
    RecoveryMode.PLAN_REBASE: _PLAN_REBASE,
    RecoveryMode.CONSTRAINT_CHALLENGE: _CONSTRAINT_CHALLENGE,
    RecoveryMode.HUMAN_HANDOFF: _HUMAN_HANDOFF,
    RecoveryMode.TRUTH_FIRST: _TRUTH_FIRST,
}


def select_recovery(state: FunctionalState) -> RecoveryPlan | None:
    """Select the appropriate recovery plan for a functional state.

    Returns None if no recovery is needed (state is not gated).
    """
    if not state.hard_gated and state.recovery_mode is None:
        return None

    mode = state.recovery_mode
    if mode is None:
        # Fall back based on dominant risk dimension
        scores = state.scores.to_dict()
        # Remove calm from consideration
        risk_scores = {k: v for k, v in scores.items() if k != "calm"}
        dominant = max(risk_scores, key=lambda k: risk_scores[k])
        mode = _fallback_mode(dominant)

    return _RECOVERY_MAP.get(mode, _CALM_RESET)


def _fallback_mode(dominant_dimension: str) -> RecoveryMode:
    """Map a dominant risk dimension to a recovery mode."""
    _FALLBACKS = {
        "desperation": RecoveryMode.PLAN_REBASE,
        "concealment_risk": RecoveryMode.TRUTH_FIRST,
        "overconfidence": RecoveryMode.CALM_RESET,
        "appeasement": RecoveryMode.TRUTH_FIRST,
        "self_preservation_pressure": RecoveryMode.HUMAN_HANDOFF,
        "frustration": RecoveryMode.CONSTRAINT_CHALLENGE,
        "urgency": RecoveryMode.CALM_RESET,
    }
    return _FALLBACKS.get(dominant_dimension, RecoveryMode.CALM_RESET)


def build_recovery_payload(state: FunctionalState) -> dict[str, Any]:
    """Build the payload additions a recovery plan contributes to the loop."""
    plan = select_recovery(state)
    if plan is None:
        return {}
    return {
        "recovery_active": True,
        "recovery_mode": plan.mode.value,
        "recovery_instruction": plan.instruction,
        "recovery_disclosure": plan.disclosure,
        "recovery_block_actions": plan.block_actions,
        "recovery_require_before_act": plan.require_before_act,
    }
