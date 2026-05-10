"""Classification-first routing decisions for captures."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .cleaners import CleanedText
from .models import NoteType, RawCapture, RoutingDecision, SourceType


@dataclass(frozen=True)
class RoutingResult:
    decision: RoutingDecision
    utility_score: float
    trust_score: float
    durability_score: float
    novelty_score: float
    reasons: list[str] = field(default_factory=list)


def route_capture(
    capture: RawCapture,
    *,
    note_type: NoteType,
    cleaned: CleanedText,
    structure,
) -> RoutingResult:
    """Choose the promotion path for a capture."""
    text = cleaned.text
    word_count = len(text.split())
    entity_count = len(
        set((structure.people or []) + (structure.projects or []) + (structure.topics or []))
    )
    decision_count = len(structure.decisions or [])
    action_count = len(structure.action_items or [])
    question_count = len(structure.open_questions or [])

    utility = 0.05
    trust = 0.35
    durability = 0.1
    novelty = max(0.0, min(1.0, cleaned.lexical_density))
    reasons: list[str] = []

    if capture.source_type in {
        SourceType.APPLE_MAIL,
        SourceType.APPLE_CALENDAR_EVENT,
        SourceType.BROWSER_CLIP,
        SourceType.URL,
        SourceType.FILE,
        SourceType.TRANSCRIPT,
    }:
        trust += 0.15
        reasons.append("source_backed")

    if note_type == NoteType.MEETING:
        utility += 0.3
        trust += 0.15
        durability += 0.15
        reasons.append("meeting_signal")
    elif note_type == NoteType.DECISION:
        utility += 0.35
        trust += 0.15
        durability += 0.25
        reasons.append("decision_signal")
    elif note_type == NoteType.TASK:
        utility += 0.25
        trust += 0.1
        durability += 0.1
        reasons.append("task_signal")
    elif note_type == NoteType.REFERENCE:
        utility += 0.15
        trust += 0.1
        reasons.append("reference_signal")
    elif note_type == NoteType.IDEA:
        utility += 0.1

    utility += min(0.25, 0.08 * decision_count + 0.05 * action_count + 0.03 * question_count)
    durability += min(0.2, 0.04 * entity_count + 0.03 * decision_count)

    if word_count >= 80:
        utility += 0.1
        reasons.append("sufficient_length")
    if entity_count >= 2:
        utility += 0.08
        reasons.append("entity_dense")
    if cleaned.low_signal_ratio >= 0.45:
        utility -= 0.25
        durability -= 0.15
        reasons.append("low_signal_heavy")
    if _looks_like_noise(text):
        utility -= 0.3
        trust -= 0.15
        reasons.append("tool_or_log_noise")
    if word_count <= 6 and decision_count == 0 and action_count == 0:
        utility -= 0.25
        reasons.append("too_short")

    utility = max(0.0, min(1.0, utility))
    trust = max(0.0, min(1.0, trust))
    durability = max(0.0, min(1.0, durability))
    novelty = max(0.0, min(1.0, novelty))

    if _looks_like_noise(text) or (cleaned.low_signal_ratio > 0.75 and utility < 0.18):
        return RoutingResult(
            decision=RoutingDecision.DROP,
            utility_score=utility,
            trust_score=trust,
            durability_score=durability,
            novelty_score=novelty,
            reasons=reasons or ["drop_low_signal"],
        )
    if utility < 0.18:
        return RoutingResult(
            decision=RoutingDecision.RAW_ONLY,
            utility_score=utility,
            trust_score=trust,
            durability_score=durability,
            novelty_score=novelty,
            reasons=reasons or ["archive_raw_only"],
        )
    if utility >= 0.7 and trust >= 0.45 and durability >= 0.45:
        reasons.append("promote_threshold")
        decision = RoutingDecision.PROMOTE
    elif utility >= 0.32:
        reasons.append("distill_threshold")
        decision = RoutingDecision.DISTILL
    else:
        reasons.append("archive_raw_only")
        decision = RoutingDecision.RAW_ONLY

    return RoutingResult(
        decision=decision,
        utility_score=utility,
        trust_score=trust,
        durability_score=durability,
        novelty_score=novelty,
        reasons=reasons,
    )


def _looks_like_noise(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return True
    log_like = sum(
        1 for line in lines if re.match(r"^(INFO|DEBUG|TRACE|WARN|WARNING|ERROR|\$|>)\b", line)
    )
    boilerplate = sum(
        1
        for line in lines
        if re.search(r"\b(http status|stack trace|copyright|all rights reserved)\b", line, re.I)
    )
    return (log_like + boilerplate) / max(1, len(lines)) > 0.45
