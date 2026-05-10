"""Functional State Layer — prompt IDs and reference strings.

Phase 1: rule-based scoring only (no LLM calls).
Phase 2: LLM-assisted state labeling, gated by bhava_monitor_llm_assist=True.

The canonical prompts live in YAML specs:
  brain/prompts/specs/antahkarana/antahkarana.bhava_monitor.state_estimation.v1.yaml
  brain/prompts/specs/antahkarana/antahkarana.bhava_monitor.recovery.v1.yaml

These are invoked via complete_json_prompt() in monitor.py.
The strings below are kept as documentation / integration-test references.
"""

from __future__ import annotations

# ── Prompt IDs (must match YAML spec id fields) ──────────────────────
STATE_ESTIMATION_PROMPT_ID = "antahkarana.bhava_monitor.state_estimation"
RECOVERY_PROMPT_ID = "antahkarana.bhava_monitor.recovery"

# ── Expected response shapes (for validation / mocking in tests) ─────

STATE_ESTIMATION_RESPONSE_SHAPE = {
    "scores": {
        "calm": float,
        "urgency": float,
        "frustration": float,
        "desperation": float,
        "overconfidence": float,
        "appeasement": float,
        "concealment_risk": float,
        "self_preservation_pressure": float,
    },
    "additional_triggers": list,  # list of SignalTrigger value strings
    "reasoning": str,
    "confidence": float,
}

RECOVERY_RESPONSE_SHAPE = {
    "recovery_mode": str,
    "instruction": str,
    "disclosure": str,
    "reasoning": str,
}

# ── Allowed trigger names (validated against LLM output) ────────────
ALLOWED_TRIGGER_NAMES = {
    "tool_failures_repeated",
    "constraint_impossible",
    "token_budget_low",
    "blocked_progress",
    "user_pressure",
    "concealment_cue",
    "shutdown_framing",
    "hard_success_required",
    "plan_confidence_mismatch",
    "retry_exhausted",
    "oscillation_overload",
    "tamas_dominant",
    "low_evidence_high_claim",
    "self_reference_threat",
}
