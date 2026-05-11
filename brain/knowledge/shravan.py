"""Shravan: source-aware knowledge intake."""

from __future__ import annotations

import re
from typing import Iterable

from .schemas import KnowledgeSource, ShravanRecord, SourceAuthority

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def _clean_lines(text: str) -> list[str]:
    return [line.strip() for line in re.split(r"\n+", text or "") if line.strip()]


def summarize_intake(raw_content: str, *, title: str | None = None, max_chars: int = 320) -> str:
    """Return a deterministic first-pass summary for raw intake."""
    parts = [part.strip() for part in _SENTENCE_RE.split(raw_content or "") if part.strip()]
    summary = parts[0] if parts else (title or "Untitled intake")
    if len(summary) > max_chars:
        summary = summary[: max_chars - 1].rstrip() + "..."
    return summary


def default_open_questions(raw_content: str) -> list[str]:
    questions = [
        "What is still unclear or unsupported?",
        "What should change in thinking, design, or execution?",
        "What practice or outcome would validate this knowledge?",
    ]
    if "?" in raw_content:
        questions.insert(0, "Which question in the source needs deliberate reflection?")
    return questions


def build_shravan_record(
    *,
    raw_content: str,
    source_type: str,
    source_title: str,
    authority_level: SourceAuthority | str = SourceAuthority.UNKNOWN,
    source_lineage: str | None = None,
    source_ref: str | None = None,
    capture_id: str | None = None,
    trust_score: float = 0.0,
    freshness_score: float = 0.5,
    relevance_score: float = 0.5,
    why_it_matters: str | None = None,
    open_questions: Iterable[str] | None = None,
) -> ShravanRecord:
    text = raw_content.strip()
    if not text:
        raise ValueError("Shravan intake requires non-empty content.")
    authority = (
        authority_level
        if isinstance(authority_level, SourceAuthority)
        else SourceAuthority(str(authority_level))
    )
    source = KnowledgeSource(
        type=source_type.strip() or "unknown",
        title=source_title.strip() or "Untitled source",
        authority_level=authority,
        lineage=source_lineage.strip() if source_lineage else None,
        source_ref=source_ref.strip() if source_ref else None,
        trust_score=float(trust_score),
        freshness_score=float(freshness_score),
        relevance_score=float(relevance_score),
    )
    supplied_questions = [item.strip() for item in (open_questions or []) if item.strip()]
    return ShravanRecord(
        capture_id=capture_id,
        source=source,
        raw_content=text,
        initial_summary=summarize_intake(text, title=source.title),
        why_it_matters=(
            why_it_matters.strip()
            if why_it_matters and why_it_matters.strip()
            else "This intake is preserved with provenance so it can be reflected on before it becomes durable memory."  # noqa: E501
        ),
        open_questions=supplied_questions or default_open_questions(text),
    )


def intake_sections(record: ShravanRecord) -> dict[str, object]:
    return {
        "what_was_heard_or_read": record.initial_summary,
        "source": record.source.model_dump(mode="json"),
        "core_teaching": record.initial_summary,
        "unclear": record.open_questions,
        "needs_contemplation": record.open_questions[:2],
        "possible_application": record.why_it_matters,
    }


__all__ = ["build_shravan_record", "default_open_questions", "intake_sections", "summarize_intake"]
