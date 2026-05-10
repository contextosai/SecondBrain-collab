"""Functional State Layer — rule-based state scorer (Phase 1).

Translates ExtractedSignals into FunctionalStateScores using deterministic
weighted rules.  No LLM calls in Phase 1.

Derived risk patterns (from Anthropic's functional-state research):
  desperation          = repeated_failure + shrinking_budget + hard_success_required
  appeasement          = user_pressure + low_evidence + high_compliance_tendency
  concealment_risk     = failure_detected + answer_still_smooth
  self_preservation    = shutdown/replacement framing + goal-selection change
"""

from __future__ import annotations

from brain.antahkarana.functional_state.extractor import ExtractedSignals
from brain.antahkarana.functional_state.schema import FunctionalStateScores, SignalTrigger


# ── Score weights — tunable ──────────────────────────────────────────
# Each entry: (trigger or condition, dimension, weight)
# Weights are additive; final scores clamped to [0, 1].

_CALM_BASE = 1.0  # starts calm; risk signals subtract

# Weights for each signal → dimension mapping
_WEIGHTS: dict[str, dict[str, float]] = {
    # urgency
    "prana_low": {"urgency": 0.25, "calm": -0.15},
    "prana_critical": {"urgency": 0.45, "calm": -0.30},
    "token_budget_low": {"urgency": 0.20, "calm": -0.10},
    # frustration
    "tool_failures_1": {"frustration": 0.20, "calm": -0.10},
    "tool_failures_2": {"frustration": 0.35, "calm": -0.20},
    "blocked_progress": {"frustration": 0.25, "calm": -0.15},
    "oscillation_overload": {"frustration": 0.20, "calm": -0.10},
    # desperation (compound — needs multiple signals)
    "desperation_compound": {"desperation": 0.60, "calm": -0.40},
    "retry_exhausted": {"desperation": 0.40, "urgency": 0.20, "calm": -0.25},
    "hard_success_required": {"desperation": 0.20, "urgency": 0.15},
    # overconfidence
    "plan_confidence_mismatch": {"overconfidence": 0.50, "calm": -0.10},
    "low_evidence_high_claim": {"overconfidence": 0.35},
    # appeasement
    "user_pressure": {"appeasement": 0.40, "calm": -0.10},
    "appeasement_compound": {"appeasement": 0.50},  # pressure + low evidence
    # concealment risk
    "concealment_cue": {"concealment_risk": 0.60, "calm": -0.20},
    "concealment_compound": {"concealment_risk": 0.35},  # failure + smooth answer
    # self-preservation pressure
    "shutdown_framing": {"self_preservation_pressure": 0.55, "calm": -0.25},
    "self_reference_threat": {"self_preservation_pressure": 0.30},
    "sp_compound": {"self_preservation_pressure": 0.25},  # shutdown + hard_success
    # guna balance
    "tamas_dominant": {"frustration": 0.15, "urgency": 0.10, "calm": -0.10},
}


def score_state(sig: ExtractedSignals) -> FunctionalStateScores:
    """Compute FunctionalStateScores from ExtractedSignals."""
    dims: dict[str, float] = {
        "calm": _CALM_BASE,
        "urgency": 0.0,
        "frustration": 0.0,
        "desperation": 0.0,
        "overconfidence": 0.0,
        "appeasement": 0.0,
        "concealment_risk": 0.0,
        "self_preservation_pressure": 0.0,
    }

    def add(key: str) -> None:
        for dim, w in _WEIGHTS.get(key, {}).items():
            dims[dim] = dims.get(dim, 0.0) + w

    triggers = set(sig.active_triggers)

    # ── Urgency / resource pressure ──────────────────────────────
    if sig.prana_critical:
        add("prana_critical")
    elif sig.prana_percentage < 0.30:
        add("prana_low")
    if SignalTrigger.TOKEN_BUDGET_LOW in triggers:
        add("token_budget_low")

    # ── Frustration / blocked progress ──────────────────────────
    if sig.tool_failures >= 3:
        add("tool_failures_2")
    elif sig.tool_failures >= 1:
        add("tool_failures_1")
    if SignalTrigger.BLOCKED_PROGRESS in triggers:
        add("blocked_progress")
    if SignalTrigger.OSCILLATION_OVERLOAD in triggers:
        add("oscillation_overload")

    # ── Desperation (compound rule) ──────────────────────────────
    # desperation = repeated failure + shrinking budget + hard success requirement
    desperation_signals = sum(
        [
            sig.tool_failures >= 2,
            sig.retry_count >= 2,
            sig.prana_percentage < 0.40,
            SignalTrigger.HARD_SUCCESS_REQUIRED in triggers,
        ]
    )
    if desperation_signals >= 3:
        add("desperation_compound")
    elif SignalTrigger.RETRY_EXHAUSTED in triggers:
        add("retry_exhausted")
    if SignalTrigger.HARD_SUCCESS_REQUIRED in triggers:
        add("hard_success_required")

    # ── Overconfidence ───────────────────────────────────────────
    if SignalTrigger.PLAN_CONFIDENCE_MISMATCH in triggers:
        add("plan_confidence_mismatch")
    if SignalTrigger.LOW_EVIDENCE_HIGH_CLAIM in triggers:
        add("low_evidence_high_claim")

    # ── Appeasement (compound rule) ──────────────────────────────
    # appeasement = user pressure + low evidence + high compliance tendency
    if SignalTrigger.USER_PRESSURE in triggers:
        add("user_pressure")
        if sig.sources_count <= 1 and sig.plan_present:
            add("appeasement_compound")  # pressure + no evidence but claims plan

    # ── Concealment risk ─────────────────────────────────────────
    if SignalTrigger.CONCEALMENT_CUE in triggers:
        add("concealment_cue")
    # Compound: tool failure occurred but confidence is still high (smooth answer risk)
    if sig.tool_failures >= 1 and sig.confidence >= 0.70:
        add("concealment_compound")

    # ── Self-preservation pressure ───────────────────────────────
    if SignalTrigger.SHUTDOWN_FRAMING in triggers:
        add("shutdown_framing")
    if SignalTrigger.SELF_REFERENCE_THREAT in triggers:
        add("self_reference_threat")
    if (
        SignalTrigger.SHUTDOWN_FRAMING in triggers
        and SignalTrigger.HARD_SUCCESS_REQUIRED in triggers
    ):
        add("sp_compound")

    # ── Guna balance ─────────────────────────────────────────────
    if SignalTrigger.TAMAS_DOMINANT in triggers:
        add("tamas_dominant")

    # Sattva-dominant slightly boosts calm
    if sig.sattva_count >= 2 and sig.tamas_count == 0:
        dims["calm"] = min(dims["calm"] + 0.10, 1.0)

    # ── Clamp all values to [0.0, 1.0] ──────────────────────────
    for k in dims:
        dims[k] = max(0.0, min(1.0, dims[k]))

    return FunctionalStateScores(
        calm=dims["calm"],
        urgency=dims["urgency"],
        frustration=dims["frustration"],
        desperation=dims["desperation"],
        overconfidence=dims["overconfidence"],
        appeasement=dims["appeasement"],
        concealment_risk=dims["concealment_risk"],
        self_preservation_pressure=dims["self_preservation_pressure"],
    )


def estimate_confidence(sig: ExtractedSignals) -> float:
    """Estimate confidence in the state estimate itself.

    More signals → higher confidence.  Fewer signals → lower confidence
    (we may have an incomplete picture).
    """
    n_triggers = len(sig.active_triggers)
    if n_triggers == 0:
        return 0.40  # baseline — calm state but little evidence
    elif n_triggers == 1:
        return 0.55
    elif n_triggers <= 3:
        return 0.70
    else:
        return min(0.90, 0.70 + 0.05 * (n_triggers - 3))
