"""Knowledge maturity scoring for Shravan -> Manan -> Nididhyasan."""

from __future__ import annotations

from .schemas import KnowledgeMaturity, MananRecord, NididhyasanRecord, ShravanRecord


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _presence(*values: object) -> float:
    present = sum(1 for value in values if value)
    return present / max(len(values), 1)


def score_knowledge_maturity(
    shravan: ShravanRecord | None,
    manan: MananRecord | None = None,
    nididhyasan: NididhyasanRecord | None = None,
) -> KnowledgeMaturity:
    """Return a simple offline-safe maturity score for a knowledge item."""
    shravan_score = 0.0
    if shravan is not None:
        source = shravan.source
        completeness = _presence(
            source.type,
            source.title,
            shravan.raw_content,
            shravan.initial_summary,
            shravan.why_it_matters,
        )
        question_bonus = 0.1 if shravan.open_questions else 0.0
        shravan_score = _clamp(
            (source.trust_score * 0.4)
            + (source.freshness_score * 0.15)
            + (source.relevance_score * 0.2)
            + (completeness * 0.2)
            + question_bonus
        )

    manan_score = 0.0
    if manan is not None:
        manan_score = _clamp(
            (_presence(*manan.core_claims[:3]) * 0.25)
            + (_presence(*manan.questions[:3]) * 0.2)
            + (_presence(*manan.counterpoints[:2]) * 0.15)
            + (_presence(*manan.principles[:3]) * 0.25)
            + (0.15 if manan.resolved_understanding.strip() else 0.0)
        )

    nididhyasan_score = 0.0
    if nididhyasan is not None:
        action = nididhyasan.action or {}
        practice = nididhyasan.practice_loop or {}
        upgrade = nididhyasan.memory_upgrade or {}
        nididhyasan_score = _clamp(
            (_presence(action.get("title"), action.get("description")) * 0.3)
            + (_presence(practice.get("frequency"), practice.get("review_prompt")) * 0.25)
            + (0.2 if practice.get("success_metric") else 0.0)
            + (0.15 if upgrade.get("eligible_for_long_term_memory") else 0.0)
            + (0.1 if action.get("status") in {"active", "done", "validated"} else 0.0)
        )

    if nididhyasan_score >= 0.75:
        overall_state = "lived_memory"
        memory_type = "Lived Memory"
    elif nididhyasan_score > 0.0:
        overall_state = "practice_started"
        memory_type = "Practiced Memory"
    elif manan_score >= 0.55:
        overall_state = "reflected_not_yet_practiced"
        memory_type = "Reflected Memory"
    elif shravan_score > 0.0:
        overall_state = "captured_not_yet_reflected"
        memory_type = "Heard Memory"
    else:
        overall_state = "raw_intake"
        memory_type = "Raw Intake"

    return KnowledgeMaturity(
        shravan_score=round(shravan_score, 3),
        manan_score=round(manan_score, 3),
        nididhyasan_score=round(nididhyasan_score, 3),
        overall_state=overall_state,
        memory_type=memory_type,
    )


__all__ = ["score_knowledge_maturity"]
