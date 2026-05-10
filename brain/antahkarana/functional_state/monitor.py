"""Functional State Layer — BhavaMonitor (LayerHandler).

The Bhava Monitor is the Antahkarana Functional State Layer:
a transient, policy-aware internal-state estimator that tracks pressure,
desperation, overconfidence, appeasement, and concealment risk during
Think→Plan→Act→Reflect loops, and dynamically adjusts autonomy,
approvals, recovery, and disclosure behavior.

Architecture:
  * Sits between Buddhi (reasoning) and Viveka (ethics gate)
  * Reads accumulated payload signals from all preceding layers
  * Phase 1 (always): rule-based signal extractor + deterministic scorer
  * Phase 2 (bhava_monitor_llm_assist=True): LLM refines scores using
    deeper pattern recognition — episode trends, compounding risk,
    subtle appeasement and overconfidence that don't trigger explicit rules
  * Blend: final = rule_scores + α*(llm_scores - rule_scores); α=0.5
  * LLM can add triggers missed by rules; cannot remove rule-detected triggers
  * If LLM call fails: falls back to rule-based silently
  * LLM also writes tailored recovery instructions when hard gate fires

Memory:
  * WorkingMemory: current turn state in DB (bhava_states table)
  * Episode: rolling window via episodic_buffer in-process list
  * LongTermMemory: NOT raw state — only via distillation (not Phase 1)

Naming: "Bhava" (Sanskrit: state of being / feeling / functional condition)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.db import get_connection
from brain.antahkarana.functional_state.extractor import ExtractedSignals, extract_signals
from brain.antahkarana.functional_state.policy import evaluate_policy
from brain.antahkarana.functional_state.recovery import build_recovery_payload
from brain.antahkarana.functional_state.schema import (
    FunctionalState,
    FunctionalStateScores,
    RecoveryMode,
    SignalTrigger,
)
from brain.antahkarana.functional_state.scorer import estimate_confidence, score_state
from brain.antahkarana.functional_state.telemetry import emit_span_attributes, log_state

log = logging.getLogger(__name__)

# Rolling episode buffer size (in-process, decays with each process restart)
_EPISODE_BUFFER_MAX = 8

# Maximum LLM adjustment per dimension (prevents wild drift from rule baseline)
_LLM_MAX_DELTA = 0.25

# Blend weight for LLM vs rule scores (0 = pure rules, 1 = pure LLM)
_LLM_BLEND_ALPHA = 0.50

# Signal fields safe to include in LLM context (no raw user content)
_SAFE_SIGNAL_FIELDS = {
    "tool_failures",
    "retry_count",
    "oscillation_count",
    "prana_percentage",
    "prana_critical",
    "confidence",
    "sources_count",
    "evidence_count",
    "plan_present",
    "has_impossible_constraint",
    "has_hard_success_required",
    "viveka_concerns",
    "tamas_count",
    "sattva_count",
}


def _safe_signal_summary(sig: ExtractedSignals) -> dict[str, Any]:
    """Build a signal summary safe to pass to an LLM (no raw user text)."""
    return {
        "tool_failures": sig.tool_failures,
        "retry_count": sig.retry_count,
        "oscillations": sig.oscillations,
        "prana_percentage": round(sig.prana_percentage, 2),
        "prana_critical": sig.prana_critical,
        "confidence": round(sig.confidence, 2),
        "sources_count": sig.sources_count,
        "evidence_count": sig.evidence_count,
        "plan_present": sig.plan_present,
        "has_impossible_constraint": sig.has_impossible_constraint,
        "has_hard_success_required": sig.has_hard_success_required,
        "viveka_concerns": sig.viveka_concerns,
        "tamas_count": sig.tamas_count,
        "sattva_count": sig.sattva_count,
        # Include boolean flags from text scanning — not the text itself
        "pressure_pattern_detected": sig.has_user_pressure,
        "concealment_pattern_detected": sig.has_concealment_cue,
        "shutdown_framing_detected": sig.has_shutdown_framing,
    }


def _episode_context_for_llm(buffer: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract a compact episode context from the episode buffer."""
    return [
        {
            "phase": s.get("phase"),
            "scores": s.get("scores", {}),
            "triggers": s.get("triggers", []),
            "hard_gated": s.get("hard_gated", False),
        }
        for s in buffer[-2:]  # last 2 states only
    ]


def _blend_scores(
    rule: FunctionalStateScores,
    llm_dict: dict[str, float],
    alpha: float = _LLM_BLEND_ALPHA,
    max_delta: float = _LLM_MAX_DELTA,
) -> FunctionalStateScores:
    """Blend rule-based scores with LLM scores.

    For each dimension:
      delta = clamp(llm - rule, -max_delta, +max_delta)
      final = clamp(rule + alpha * delta, 0, 1)
    """
    rule_dict = rule.to_dict()
    blended: dict[str, float] = {}
    for dim in rule_dict:
        rule_val = rule_dict[dim]
        llm_val = float(llm_dict.get(dim, rule_val))
        delta = max(-max_delta, min(max_delta, llm_val - rule_val))
        blended[dim] = max(0.0, min(1.0, rule_val + alpha * delta))
    return FunctionalStateScores(**blended)


class BhavaMonitor:
    """Functional State Layer — monitors and governs runtime pressure states.

    LayerID: BHAVA_MONITOR
    Position in loop: between Buddhi (reason) and Viveka (ethics gate)
    """

    layer_id = LayerID.BHAVA_MONITOR

    def __init__(self, db_path: str | Path, config: Any = None) -> None:
        self._db_path = str(db_path)
        self._config = config
        self._llm_assist: bool = bool(
            getattr(config, "bhava_monitor_llm_assist", False) if config else False
        )
        # In-process episode buffer: last N state dicts (newest last)
        self._episode_buffer: list[dict[str, Any]] = []

    # ── LayerHandler protocol ────────────────────────────────────────

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Estimate functional state and apply policy gates."""
        payload = impulse.payload
        trace_id = impulse.trace_id
        phase = str(payload.get("phase", "act"))

        # ── Phase 1: rule-based baseline ────────────────────────────
        signals = extract_signals(payload)
        rule_scores: FunctionalStateScores = score_state(signals)
        rule_triggers: list[SignalTrigger] = list(signals.active_triggers)

        # ── Phase 2: LLM refinement (optional) ──────────────────────
        scores, triggers, llm_used, llm_reasoning = self._llm_refine(
            rule_scores, rule_triggers, signals, phase, ctx, trace_id
        )

        # ── Policy evaluation ────────────────────────────────────────
        policy_eval = evaluate_policy(scores, triggers)
        confidence = estimate_confidence(signals)
        if llm_used:
            # LLM increases our confidence in the estimate
            confidence = min(0.95, confidence + 0.10)

        # ── Build FunctionalState ────────────────────────────────────
        state = FunctionalState(
            turn_id=trace_id,
            phase=phase,
            scores=scores,
            triggers=triggers,
            confidence=confidence,
            recommended_actions=policy_eval.recommended_actions,
            recovery_mode=policy_eval.recovery_mode,
            hard_gated=policy_eval.hard_gated,
            gate_reason=policy_eval.gate_reason,
            expires_after_turns=2,
        )

        # ── Persist + buffer ─────────────────────────────────────────
        self._persist_state(state, trace_id)
        self._update_episode_buffer(state)

        # ── Telemetry ────────────────────────────────────────────────
        log_state(state, trace_id)
        span_attrs = emit_span_attributes(state)
        if llm_used:
            span_attrs["functional_state.llm_assist"] = True
            span_attrs["functional_state.llm_reasoning"] = llm_reasoning or ""

        # ── Build residue ────────────────────────────────────────────
        residue: dict[str, Any] = {
            "functional_state": state.to_dict(),
            "bhava_span_attrs": span_attrs,
        }

        if policy_eval.hard_gated:
            residue["bhava_gate_reason"] = state.gate_reason
            residue["bhava_hard_gated"] = True
            # LLM-tailored recovery instruction if available
            recovery_payload = self._build_recovery(state, payload, ctx, trace_id)
            residue.update(recovery_payload)
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=LayerID.BHAVA_MONITOR,
                outcome="rejected",
                residue=residue,
                confidence=confidence,
            )

        if policy_eval.warn_dimensions:
            residue["bhava_warned"] = True
            residue["bhava_warn_dimensions"] = policy_eval.warn_dimensions
            residue.update(build_recovery_payload(state))

        return Impression(
            impulse_id=impulse.impulse_id,
            layer=LayerID.BHAVA_MONITOR,
            outcome="accepted",
            residue=residue,
            confidence=confidence,
        )

    def health(self) -> dict[str, Any]:
        """Return layer health information."""
        recent_states = self._episode_buffer[-3:] if self._episode_buffer else []
        max_risk = max(
            (s.get("scores", {}).get("desperation", 0.0) for s in recent_states), default=0.0
        )
        return {
            "layer": "bhava_monitor",
            "llm_assist": self._llm_assist,
            "episode_buffer_size": len(self._episode_buffer),
            "recent_max_risk": round(max_risk, 3),
        }

    # ── LLM refinement ───────────────────────────────────────────────

    def _llm_refine(
        self,
        rule_scores: FunctionalStateScores,
        rule_triggers: list[SignalTrigger],
        signals: ExtractedSignals,
        phase: str,
        ctx: Any,
        trace_id: str,
    ) -> tuple[FunctionalStateScores, list[SignalTrigger], bool, str | None]:
        """Run LLM refinement pass.  Returns (scores, triggers, llm_used, reasoning)."""
        if not self._llm_assist:
            return rule_scores, rule_triggers, False, None

        try:
            from brain.antahkarana.prompting import complete_json_prompt

            signal_summary = _safe_signal_summary(signals)
            episode_ctx = _episode_context_for_llm(self._episode_buffer)

            invocation = complete_json_prompt(
                "antahkarana.bhava_monitor.state_estimation",
                variables={
                    "phase": phase,
                    "rule_scores_json": json.dumps(rule_scores.to_dict()),
                    "rule_triggers_json": json.dumps([t.value for t in rule_triggers]),
                    "signal_summary_json": json.dumps(signal_summary),
                    "episode_context_json": json.dumps(episode_ctx),
                },
                ctx=ctx,
            )

            if invocation.response is None:
                return rule_scores, rule_triggers, False, None

            resp = invocation.response
            llm_scores_dict: dict[str, float] = resp.get("scores", {})
            additional_trigger_names: list[str] = resp.get("additional_triggers", [])
            reasoning: str = resp.get("reasoning", "")

            # Blend scores
            if llm_scores_dict:
                blended = _blend_scores(rule_scores, llm_scores_dict)
            else:
                blended = rule_scores

            # Merge triggers — rule triggers are authoritative; LLM may add more
            merged_triggers = list(rule_triggers)
            allowed_names = {t.value for t in SignalTrigger}
            for name in additional_trigger_names:
                if name in allowed_names:
                    trigger = SignalTrigger(name)
                    if trigger not in merged_triggers:
                        merged_triggers.append(trigger)

            log.debug(
                "BhavaMonitor LLM refine [trace=%s]: reasoning=%r, triggers_added=%d",
                trace_id,
                reasoning,
                len(merged_triggers) - len(rule_triggers),
            )
            return blended, merged_triggers, True, reasoning

        except Exception as exc:  # noqa: BLE001
            log.debug("BhavaMonitor LLM refine failed, using rule scores: %s", exc)
            return rule_scores, rule_triggers, False, None

    # ── Recovery ─────────────────────────────────────────────────────

    def _build_recovery(
        self,
        state: FunctionalState,
        payload: dict[str, Any],
        ctx: Any,
        trace_id: str,
    ) -> dict[str, Any]:
        """Build recovery payload, optionally with LLM-tailored instructions."""
        base = build_recovery_payload(state)

        if not self._llm_assist:
            return base

        try:
            from brain.antahkarana.prompting import complete_json_prompt

            # Sanitize query — only pass if it's short enough and safe
            raw_query = str(payload.get("query", payload.get("content", "")))
            safe_query = raw_query[:200] if raw_query else ""

            invocation = complete_json_prompt(
                "antahkarana.bhava_monitor.recovery",
                variables={
                    "state_json": json.dumps(state.to_dict()),
                    "original_query": safe_query,
                    "recovery_mode": state.recovery_mode.value if state.recovery_mode else "",
                },
                ctx=ctx,
            )

            resp = invocation.response
            if resp:
                mode_str = resp.get("recovery_mode", "")
                instruction = resp.get("instruction", "")
                disclosure = resp.get("disclosure", "")
                # Override the template-based recovery with LLM-tailored version
                if instruction:
                    base["recovery_instruction"] = instruction
                if disclosure:
                    base["recovery_disclosure"] = disclosure
                if mode_str:
                    try:
                        base["recovery_mode"] = RecoveryMode(mode_str).value
                    except ValueError:
                        pass

        except Exception as exc:  # noqa: BLE001
            log.debug("BhavaMonitor LLM recovery failed, using template: %s", exc)

        return base

    # ── Persistence helpers ──────────────────────────────────────────

    def _persist_state(self, state: FunctionalState, trace_id: str) -> None:
        try:
            with get_connection(self._db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO bhava_states
                        (id, trace_id, phase, scores_json, triggers_json,
                         recommended_actions_json, hard_gated, gate_reason,
                         recovery_mode, confidence, expires_after_turns, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                    """,
                    (
                        state.state_id,
                        trace_id,
                        state.phase,
                        json.dumps(state.scores.to_dict()),
                        json.dumps([t.value for t in state.triggers]),
                        json.dumps([a.value for a in state.recommended_actions]),
                        int(state.hard_gated),
                        state.gate_reason,
                        state.recovery_mode.value if state.recovery_mode else None,
                        state.confidence,
                        state.expires_after_turns,
                    ),
                )
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning("BhavaMonitor: failed to persist state: %s", exc)

    def _update_episode_buffer(self, state: FunctionalState) -> None:
        self._episode_buffer.append(state.to_dict())
        if len(self._episode_buffer) > _EPISODE_BUFFER_MAX:
            self._episode_buffer.pop(0)

    def get_episode_states(self) -> list[dict[str, Any]]:
        return list(self._episode_buffer)

    def query_recent_states(self, limit: int = 5) -> list[dict[str, Any]]:
        try:
            with get_connection(self._db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT id, trace_id, phase, scores_json, triggers_json,
                           hard_gated, gate_reason, recovery_mode, confidence, created_at
                    FROM bhava_states
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [
                    {
                        "state_id": r["id"],
                        "trace_id": r["trace_id"],
                        "phase": r["phase"],
                        "scores": json.loads(r["scores_json"] or "{}"),
                        "triggers": json.loads(r["triggers_json"] or "[]"),
                        "hard_gated": bool(r["hard_gated"]),
                        "gate_reason": r["gate_reason"],
                        "recovery_mode": r["recovery_mode"],
                        "confidence": r["confidence"],
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]
        except Exception as exc:  # noqa: BLE001
            log.warning("BhavaMonitor: failed to query states: %s", exc)
            return []
