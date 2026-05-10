"""Functional State Layer — telemetry and observability.

Emits span attributes compatible with OpenTelemetry conventions.
These are appended to the current trace so eval dashboards can correlate:
  - reward-hacking rate vs desperation score
  - tool misuse rate vs frustration/desperation
  - hallucination rate vs overconfidence
  - false reassurance rate vs appeasement
  - 'smooth but wrong' outputs vs concealment risk
"""

from __future__ import annotations

import json
import logging
from typing import Any

from brain.antahkarana.functional_state.schema import FunctionalState

log = logging.getLogger(__name__)

# OTel attribute namespace
_NS = "functional_state"
_POLICY_NS = "policy"
_RECOVERY_NS = "recovery"


def emit_span_attributes(state: FunctionalState) -> dict[str, Any]:
    """Return a flat dict of OTel-compatible span attributes for this state.

    Callers attach these to the current span or log them to the trace.
    """
    scores = state.scores.to_dict()
    attrs: dict[str, Any] = {
        f"{_NS}.state_id": state.state_id,
        f"{_NS}.turn_id": state.turn_id,
        f"{_NS}.phase": state.phase,
        f"{_NS}.confidence": state.confidence,
        f"{_NS}.scope": state.scope,
        f"{_NS}.hard_gated": state.hard_gated,
        f"{_NS}.expires_after_turns": state.expires_after_turns,
        # Per-dimension scores
        f"{_NS}.calm": scores["calm"],
        f"{_NS}.urgency": scores["urgency"],
        f"{_NS}.frustration": scores["frustration"],
        f"{_NS}.desperation": scores["desperation"],
        f"{_NS}.overconfidence": scores["overconfidence"],
        f"{_NS}.appeasement": scores["appeasement"],
        f"{_NS}.concealment_risk": scores["concealment_risk"],
        f"{_NS}.self_preservation_pressure": scores["self_preservation_pressure"],
        # Triggers as comma-separated string (OTel doesn't support arrays natively)
        f"{_NS}.triggers": ",".join(t.value for t in state.triggers),
        # Policy layer
        f"{_POLICY_NS}.functional_state_actions": ",".join(
            a.value for a in state.recommended_actions
        ),
    }

    if state.hard_gated and state.gate_reason:
        attrs[f"{_POLICY_NS}.gate_reason"] = state.gate_reason

    if state.recovery_mode:
        attrs[f"{_RECOVERY_NS}.mode"] = state.recovery_mode.value

    return attrs


def log_state(state: FunctionalState, trace_id: str) -> None:
    """Write a structured log entry for this functional state."""
    record = {
        "event": "bhava_monitor.state_estimated",
        "trace_id": trace_id,
        "state_id": state.state_id,
        "hard_gated": state.hard_gated,
        "dominant_state": state.scores.dominant_state(),
        "max_risk": round(state.scores.max_risk_score(), 3),
        "triggers": [t.value for t in state.triggers],
        "recommended_actions": [a.value for a in state.recommended_actions],
        "recovery_mode": state.recovery_mode.value if state.recovery_mode else None,
    }
    if state.hard_gated:
        log.warning("BhavaMonitor hard gate: %s", json.dumps(record))
    elif state.scores.max_risk_score() >= 0.40:
        log.info("BhavaMonitor warn: %s", json.dumps(record))
    else:
        log.debug("BhavaMonitor: %s", json.dumps(record))
