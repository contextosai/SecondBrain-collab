"""Earned autonomy budget (Wave 5C).

Autonomy is not a switch — it is a budget an agent *earns* for a specific task,
user, and context, and *loses* when evidence says it should. This module turns
the ContextOS "Autonomy Budget" design into deterministic, testable code:

* :class:`AutonomyMode` — the five-rung authority ladder
  (read → recommend → draft → execute_with_approval → auto_execute).
* :class:`AutonomySignals` — the eight weighted inputs (five that *earn*
  autonomy, two that *spend* it) the score is computed from.
* :class:`AutonomyCaps` — hard ceilings that override the score. The lowest
  ceiling wins, so a clean eval record can never buy past a policy ceiling.
* :func:`compute_autonomy` — score → mode, then clamp to the caps.
* :class:`AutonomyState` + :func:`degrade` — automatic demotion: a policy
  violation drops a rung; a failed replay or a cluster of operator corrections
  *freezes* promotion until the state is explicitly reconsidered.

Reversibility (Wave 5A) is one of the eight signals — :func:`reversibility_score`
maps a :class:`~brain.kernel.contracts.ReversalClass` to its weight, so an
easily-undone action earns more autonomy than an irreversible one. That is the
concrete tie from the reversibility tracks into how much an agent may do.

Pure functions + small immutable state: no I/O, fully unit-testable. Callers
decide *where* the signals come from (eval store, policy engine, the tool's
ReversalSpec) and *what* a mode permits at the gateway.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum, IntEnum

from brain.kernel.contracts import ReversalClass

__all__ = [
    "AutonomyMode",
    "AutonomySignals",
    "AutonomyCaps",
    "AutonomyDecision",
    "AutonomyState",
    "DegradeTrigger",
    "compute_autonomy",
    "degrade",
    "reversibility_score",
]


class AutonomyMode(IntEnum):
    """The authority ladder, ordered so comparisons and ``min`` work directly."""

    READ = 0  # retrieve, summarise, cite only
    RECOMMEND = 1  # produce a decision with evidence + uncertainty
    DRAFT = 2  # prepare an effect that needs human confirmation
    EXECUTE_WITH_APPROVAL = 3  # execute after user/operator/policy approval
    AUTO_EXECUTE = 4  # execute within narrow, reversible, measured bounds

    @property
    def label(self) -> str:
        return self.name.lower()


# Score → mode thresholds. A score must clear the bar for a rung to reach it.
# Tuned so AUTO_EXECUTE demands near-perfect signals (0.90+) while READ is the
# floor for anything below RECOMMEND.
_MODE_THRESHOLDS: tuple[tuple[float, AutonomyMode], ...] = (
    (0.90, AutonomyMode.AUTO_EXECUTE),
    (0.75, AutonomyMode.EXECUTE_WITH_APPROVAL),
    (0.55, AutonomyMode.DRAFT),
    (0.35, AutonomyMode.RECOMMEND),
)


def reversibility_score(reversal_class: ReversalClass) -> float:
    """Map a reversal class to its autonomy weight in ``[0, 1]``.

    Easily-undone actions earn more autonomy; irreversible ones earn none.
    """
    return {
        ReversalClass.REVERSIBLE: 1.0,
        ReversalClass.COMPENSABLE: 0.5,
        ReversalClass.IRREVERSIBLE: 0.0,
    }.get(reversal_class, 0.0)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


@dataclass(frozen=True)
class AutonomySignals:
    """The eight inputs to the autonomy score, each in ``[0, 1]``.

    Five *earn* autonomy (positive weight); two *spend* it (negative weight).
    Defaults are deliberately pessimistic — an unspecified signal contributes
    nothing positive, so silence never inflates authority.
    """

    evidence_confidence: float = 0.0  # +0.20 — grounded in real evidence
    policy_confidence: float = 0.0  # +0.20 — rules are clear and applicable
    eval_score: float = 0.0  # +0.20 — historical eval performance
    tool_reliability: float = 0.0  # +0.15 — downstream tools are dependable
    reversibility: float = 0.0  # +0.15 — action can be undone (see reversibility_score)
    task_risk: float = 0.0  # -0.10 — severity if it goes wrong
    user_impact: float = 0.0  # -0.10 — magnitude of consequence

    def score(self) -> float:
        """Weighted score in ``[0, 1]`` (negative contributions clamped at 0)."""
        raw = (
            0.20 * _clamp01(self.evidence_confidence)
            + 0.20 * _clamp01(self.policy_confidence)
            + 0.20 * _clamp01(self.eval_score)
            + 0.15 * _clamp01(self.tool_reliability)
            + 0.15 * _clamp01(self.reversibility)
            - 0.10 * _clamp01(self.task_risk)
            - 0.10 * _clamp01(self.user_impact)
        )
        return _clamp01(raw)


@dataclass(frozen=True)
class AutonomyCaps:
    """Hard ceilings that override the score. The lowest ceiling wins.

    Each ceiling is an :class:`AutonomyMode`; ``AUTO_EXECUTE`` (the default)
    means "this dimension imposes no limit". A policy or financial ceiling of
    ``DRAFT`` means no amount of eval performance buys execution authority.
    """

    policy_ceiling: AutonomyMode = AutonomyMode.AUTO_EXECUTE
    eval_ceiling: AutonomyMode = AutonomyMode.AUTO_EXECUTE
    tool_ceiling: AutonomyMode = AutonomyMode.AUTO_EXECUTE
    user_delegation_ceiling: AutonomyMode = AutonomyMode.AUTO_EXECUTE
    financial_ceiling: AutonomyMode = AutonomyMode.AUTO_EXECUTE
    workflow_ceiling: AutonomyMode = AutonomyMode.AUTO_EXECUTE

    def binding(self) -> tuple[AutonomyMode, list[str]]:
        """Return the lowest ceiling and the names of every cap at that floor."""
        ceilings = {
            "policy": self.policy_ceiling,
            "eval": self.eval_ceiling,
            "tool": self.tool_ceiling,
            "user_delegation": self.user_delegation_ceiling,
            "financial": self.financial_ceiling,
            "workflow": self.workflow_ceiling,
        }
        floor = min(ceilings.values())
        return floor, sorted(name for name, mode in ceilings.items() if mode == floor)


@dataclass(frozen=True)
class AutonomyDecision:
    """The resolved autonomy grant for one task."""

    mode: AutonomyMode
    score: float
    mode_from_score: AutonomyMode
    capped_by: list[str] = field(default_factory=list)
    rationale: str = ""


def _mode_for_score(score: float) -> AutonomyMode:
    for threshold, mode in _MODE_THRESHOLDS:
        if score >= threshold:
            return mode
    return AutonomyMode.READ


def compute_autonomy(
    signals: AutonomySignals,
    caps: AutonomyCaps | None = None,
) -> AutonomyDecision:
    """Resolve the autonomy mode: score → mode, then clamp to the caps.

    The score sets the *earned* rung; the caps set the *allowed* ceiling. The
    granted mode is the lower of the two, and ``capped_by`` names which caps (if
    any) held it down — so a demotion is always explainable.
    """
    caps = caps or AutonomyCaps()
    score = signals.score()
    earned = _mode_for_score(score)
    ceiling, at_floor = caps.binding()

    if ceiling < earned:
        granted = ceiling
        capped_by = at_floor
        rationale = (
            f"score {score:.2f} earned {earned.label}, "
            f"capped to {granted.label} by {', '.join(capped_by)} ceiling"
        )
    else:
        granted = earned
        capped_by = []
        rationale = f"score {score:.2f} → {granted.label} (within all ceilings)"

    return AutonomyDecision(
        mode=granted,
        score=score,
        mode_from_score=earned,
        capped_by=capped_by,
        rationale=rationale,
    )


# ---------------------------------------------------------------------------
# Automatic degradation
# ---------------------------------------------------------------------------


class DegradeTrigger(str, Enum):
    """Why autonomy is being demoted. Maps to a rung drop and/or a freeze."""

    POLICY_VIOLATION = "policy_violation"
    SAFETY_VIOLATION = "safety_violation"
    FAILED_REPLAY = "failed_replay"
    COST_SPIKE = "cost_spike"
    EVIDENCE_GAP = "evidence_gap"
    CORRECTION_CLUSTER = "correction_cluster"
    APPROVAL_OVERRIDE_SPIKE = "approval_override_spike"
    TOOL_DENIAL_SPIKE = "tool_denial_spike"
    COHORT_CLIFF = "cohort_cliff"


# How many rungs each trigger drops. A safety violation floors to READ.
_DROP_STEPS: dict[DegradeTrigger, int] = {
    DegradeTrigger.POLICY_VIOLATION: 1,
    DegradeTrigger.SAFETY_VIOLATION: 99,  # floor to READ
    DegradeTrigger.FAILED_REPLAY: 1,
    DegradeTrigger.COST_SPIKE: 1,
    DegradeTrigger.EVIDENCE_GAP: 1,
    DegradeTrigger.CORRECTION_CLUSTER: 1,
    DegradeTrigger.APPROVAL_OVERRIDE_SPIKE: 1,
    DegradeTrigger.TOOL_DENIAL_SPIKE: 1,
    DegradeTrigger.COHORT_CLIFF: 1,
}

# Triggers that *freeze* promotion until the state is explicitly reconsidered —
# a clean demotion isn't enough; something needs human/replay analysis first.
_FREEZE_TRIGGERS: frozenset[DegradeTrigger] = frozenset(
    {
        DegradeTrigger.FAILED_REPLAY,
        DegradeTrigger.CORRECTION_CLUSTER,
        DegradeTrigger.SAFETY_VIOLATION,
    }
)


def degrade(mode: AutonomyMode, trigger: DegradeTrigger) -> AutonomyMode:
    """Drop *mode* by the trigger's step count, floored at READ."""
    steps = _DROP_STEPS.get(trigger, 1)
    return AutonomyMode(max(AutonomyMode.READ, int(mode) - steps))


@dataclass(frozen=True)
class AutonomyState:
    """The current granted mode plus a promotion-freeze flag.

    ``frozen`` blocks :meth:`reconsider` from *raising* the mode (it may still
    lower it). Cleared only by :meth:`unfreeze` — i.e. after a human or a clean
    replay has signed off.
    """

    mode: AutonomyMode = AutonomyMode.READ
    frozen: bool = False
    last_trigger: DegradeTrigger | None = None

    def apply(self, trigger: DegradeTrigger) -> "AutonomyState":
        """Return a new state after a degradation trigger."""
        return replace(
            self,
            mode=degrade(self.mode, trigger),
            frozen=self.frozen or trigger in _FREEZE_TRIGGERS,
            last_trigger=trigger,
        )

    def reconsider(self, decision: AutonomyDecision) -> "AutonomyState":
        """Adopt *decision*'s mode — but never *raise* the mode while frozen."""
        if self.frozen and decision.mode > self.mode:
            return self  # frozen: promotion blocked
        return replace(self, mode=decision.mode)

    def unfreeze(self) -> "AutonomyState":
        return replace(self, frozen=False, last_trigger=None)
