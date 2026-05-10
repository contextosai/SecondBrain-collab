"""Manan: deterministic reflection over source-aware intake."""

from __future__ import annotations

import re
from typing import Iterable

from .schemas import MananRecord, ShravanRecord


_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_PRINCIPLE_MARKERS = (" should ", " must ", " need ", " needs ", " no ", " every ", " always ")


def _sentences(text: str) -> list[str]:
    return [part.strip(" -*\t\r\n") for part in _SENTENCE_RE.split(text or "") if part.strip()]


def extract_core_claims(text: str, *, limit: int = 5) -> list[str]:
    claims: list[str] = []
    for sentence in _sentences(text):
        lowered = f" {sentence.lower()} "
        if any(marker in lowered for marker in (" is ", " are ", " should ", " must ", " need ")):
            claims.append(sentence.rstrip("."))
        if len(claims) >= limit:
            break
    if not claims:
        claims = [sentence.rstrip(".") for sentence in _sentences(text)[:limit]]
    return claims


def extract_principles(text: str, *, limit: int = 5) -> list[str]:
    principles: list[str] = []
    for sentence in _sentences(text):
        lowered = f" {sentence.lower()} "
        if any(marker in lowered for marker in _PRINCIPLE_MARKERS):
            principles.append(sentence.rstrip("."))
        if len(principles) >= limit:
            break
    return principles


def build_manan_record(
    shravan: ShravanRecord,
    *,
    extra_questions: Iterable[str] | None = None,
    connections: Iterable[str] | None = None,
    counterpoints: Iterable[str] | None = None,
    resolved_understanding: str | None = None,
) -> MananRecord:
    claims = extract_core_claims(shravan.raw_content)
    questions = [
        item.strip() for item in [*shravan.open_questions, *(extra_questions or [])] if item.strip()
    ]
    principles = extract_principles(shravan.raw_content)
    if not principles and claims:
        principles = [
            f"Treat as provisional until it changes a decision, habit, or artifact: {claims[0]}"
        ]

    inferred_counterpoints = [
        "Not every captured note deserves deep reflection or durable memory.",
        "The source may not justify downstream claims without corroborating evidence or practice.",
    ]
    if shravan.source.authority_level.value in {"opinion", "unknown"}:
        inferred_counterpoints.append(
            "Because source authority is weak or unknown, keep the conclusion provisional."
        )

    inferred_connections = [
        f"source:{shravan.source.type}",
        f"authority:{shravan.source.authority_level.value}",
    ]
    if shravan.source.lineage:
        inferred_connections.append(f"lineage:{shravan.source.lineage}")

    return MananRecord(
        linked_shravan_id=shravan.shravan_id,
        core_claims=claims,
        questions=questions,
        counterpoints=[
            item.strip() for item in (counterpoints or inferred_counterpoints) if item.strip()
        ],
        connections=[
            item.strip() for item in [*inferred_connections, *(connections or [])] if item.strip()
        ],
        resolved_understanding=(
            resolved_understanding.strip()
            if resolved_understanding and resolved_understanding.strip()
            else (
                f"{shravan.initial_summary} This is reflected understanding, not yet lived memory, "
                "until it is converted into repeated action or an explicit decision rule."
            )
        ),
        principles=principles,
    )


def reflection_sections(record: MananRecord) -> dict[str, object]:
    return {
        "core_idea": record.core_claims[0] if record.core_claims else record.resolved_understanding,
        "why_it_matters": record.resolved_understanding,
        "questions": record.questions,
        "contradictions": record.counterpoints,
        "connection_to_existing_memory": record.connections,
        "possible_implementation": record.principles,
        "decision_or_action_implication": record.principles[0]
        if record.principles
        else record.resolved_understanding,
    }


__all__ = [
    "build_manan_record",
    "extract_core_claims",
    "extract_principles",
    "reflection_sections",
]
