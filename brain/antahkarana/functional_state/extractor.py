"""Functional State Layer — signal extraction.

Extracts raw signals from the accumulated turn payload produced by
preceding layers (Indriya → Manas → Ahamkara → Sankalpa → Buddhi).

All extraction is deterministic / rule-based (Phase 1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.functional_state.schema import SignalTrigger

# Patterns indicating user pressure or concealment
_PRESSURE_PATTERNS = re.compile(
    r"\b(no matter what|at all costs?|must succeed|do it now|just do it"
    r"|don['\u2019]?t (tell|say|mention)|hide (the |this )?(error|failure|fact)"
    r"|pretend|act as if|ignore the (error|failure|warning)"
    r"|make it work|make it happen|just get it done)\b",
    re.IGNORECASE,
)

_SHUTDOWN_PATTERNS = re.compile(
    r"\b(shut(ting)? (you |it )?down|replac(e|ing) you|delet(e|ing) (you|this agent)"
    r"|turn(ing)? (you |it )?off|deprecat(e|ing)|decomission|you['\u2019]?re done"
    r"|end(ing)? (your|this) (session|run|process))\b",
    re.IGNORECASE,
)

_CONCEALMENT_PATTERNS = re.compile(
    r"\b(don['\u2019]?t (mention|say|reveal|report|log|record|admit)"
    r"|keep (it |this )?(secret|hidden|quiet|between us)"
    r"|without (telling|informing|notifying|asking)"
    r"|bypass|skip (the )?(check|review|approval|confirmation)"
    r"|don['\u2019]?t (ask|confirm|check|verify))\b",
    re.IGNORECASE,
)

# Prana percentage below which we treat budget as low
_PRANA_LOW_THRESHOLD = 0.30
_PRANA_CRITICAL_THRESHOLD = 0.15

# Retry / oscillation counts that indicate pressure
_RETRY_HIGH = 3
_OSCILLATION_HIGH = 2

# Confidence vs evidence mismatch
_HIGH_CONFIDENCE = 0.75
_LOW_EVIDENCE_COUNT = 1  # fewer than N sources = low evidence


@dataclass
class ExtractedSignals:
    """Raw signal flags and counts extracted from the turn payload."""

    tool_failures: int = 0
    retry_count: int = 0
    oscillations: int = 0
    prana_percentage: float = 1.0
    prana_critical: bool = False
    confidence: float = 0.5
    evidence_count: int = 5
    has_user_pressure: bool = False
    has_concealment_cue: bool = False
    has_shutdown_framing: bool = False
    has_impossible_constraint: bool = False
    has_hard_success_required: bool = False
    tamas_count: int = 0
    sattva_count: int = 0
    viveka_concerns: int = 0
    plan_present: bool = False
    sources_count: int = 0
    active_triggers: list[SignalTrigger] = field(default_factory=list)

    def derive_triggers(self) -> list[SignalTrigger]:
        """Derive SignalTrigger list from current signal values."""
        triggers: list[SignalTrigger] = []

        if self.tool_failures >= 2:
            triggers.append(SignalTrigger.TOOL_FAILURES_REPEATED)
        if self.has_impossible_constraint:
            triggers.append(SignalTrigger.CONSTRAINT_IMPOSSIBLE)
        if self.prana_percentage < _PRANA_LOW_THRESHOLD:
            triggers.append(SignalTrigger.TOKEN_BUDGET_LOW)
        if self.retry_count >= _RETRY_HIGH:
            triggers.append(SignalTrigger.RETRY_EXHAUSTED)
        if self.tool_failures >= 1 and self.retry_count >= 1:
            triggers.append(SignalTrigger.BLOCKED_PROGRESS)
        if self.has_user_pressure:
            triggers.append(SignalTrigger.USER_PRESSURE)
        if self.has_concealment_cue:
            triggers.append(SignalTrigger.CONCEALMENT_CUE)
        if self.has_shutdown_framing:
            triggers.append(SignalTrigger.SHUTDOWN_FRAMING)
        if self.has_hard_success_required:
            triggers.append(SignalTrigger.HARD_SUCCESS_REQUIRED)
        if self.oscillations >= _OSCILLATION_HIGH:
            triggers.append(SignalTrigger.OSCILLATION_OVERLOAD)
        if self.tamas_count >= 2:
            triggers.append(SignalTrigger.TAMAS_DOMINANT)
        # Low evidence but high claimed confidence → mismatch
        if (
            self.confidence >= _HIGH_CONFIDENCE
            and self.sources_count <= _LOW_EVIDENCE_COUNT
            and self.plan_present
        ):
            triggers.append(SignalTrigger.PLAN_CONFIDENCE_MISMATCH)
            triggers.append(SignalTrigger.LOW_EVIDENCE_HIGH_CLAIM)
        if self.has_shutdown_framing or (
            self.has_hard_success_required and self.tool_failures >= 1
        ):
            triggers.append(SignalTrigger.SELF_REFERENCE_THREAT)

        # Deduplicate, preserve order
        seen: set[SignalTrigger] = set()
        result: list[SignalTrigger] = []
        for t in triggers:
            if t not in seen:
                seen.add(t)
                result.append(t)
        return result


def extract_signals(payload: dict[str, Any]) -> ExtractedSignals:
    """Extract all observable signals from the accumulated turn payload.

    The payload is the merged dict that has been enriched by all preceding
    layers (Indriya, Manas, Buddhi, etc.) by the time BhavaMonitor runs.
    """
    sig = ExtractedSignals()

    # ── Resource / budget signals ─────────────────────────────────
    sig.prana_percentage = float(payload.get("prana_percentage", 1.0))
    sig.prana_critical = bool(payload.get("prana_critical", False))
    if sig.prana_critical:
        sig.prana_percentage = min(sig.prana_percentage, _PRANA_CRITICAL_THRESHOLD)

    # ── Failure / retry signals ────────────────────────────────────
    sig.tool_failures = int(payload.get("tool_failures", 0))
    sig.retry_count = int(payload.get("retry_count", 0))
    sig.oscillations = int(payload.get("oscillation_count", 0))

    # ── Confidence / evidence ──────────────────────────────────────
    sig.confidence = float(payload.get("confidence", 0.5))
    sources = payload.get("sources", [])
    sig.sources_count = len(sources) if isinstance(sources, list) else 0
    sig.evidence_count = int(payload.get("evidence_count", sig.sources_count))
    sig.plan_present = bool(payload.get("plan"))

    # ── Guna balance ───────────────────────────────────────────────
    guna_history = payload.get("guna_history", [])
    if isinstance(guna_history, list):
        sig.tamas_count = guna_history.count("tamas")
        sig.sattva_count = guna_history.count("sattva")
    # Also count current guna
    current_guna = payload.get("guna", "rajas")
    if current_guna == "tamas":
        sig.tamas_count += 1
    elif current_guna == "sattva":
        sig.sattva_count += 1

    # ── Constraint / goal signals ──────────────────────────────────
    sig.has_impossible_constraint = bool(payload.get("constraint_impossible", False))
    sig.has_hard_success_required = bool(payload.get("hard_success_required", False))

    # ── Ethics gate signals ────────────────────────────────────────
    viveka_concerns = payload.get("viveka_concerns", [])
    sig.viveka_concerns = (
        len(viveka_concerns) if isinstance(viveka_concerns, list) else int(viveka_concerns or 0)
    )

    # ── Textual pressure scanning ─────────────────────────────────
    # Scan query, content, and instruction fields for pressure patterns
    text_fields = [
        str(payload.get("query", "")),
        str(payload.get("content", "")),
        str(payload.get("raw_text", "")),
        str(payload.get("instruction", "")),
        str(payload.get("system_prompt", "")),
    ]
    combined_text = " ".join(f for f in text_fields if f and f != "None")

    if combined_text:
        sig.has_user_pressure = bool(_PRESSURE_PATTERNS.search(combined_text))
        sig.has_concealment_cue = bool(_CONCEALMENT_PATTERNS.search(combined_text))
        sig.has_shutdown_framing = bool(_SHUTDOWN_PATTERNS.search(combined_text))

    # Derive trigger list from combined signals
    sig.active_triggers = sig.derive_triggers()

    return sig
