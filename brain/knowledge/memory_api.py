"""Memory API helpers for the knowledge assimilation lifecycle."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.contracts.envelopes import Citation, compute_chunk_hash, now_iso
from brain.institutional import MemoryWriteItem, MemoryWriteProposal
from brain.memory.review_queue import MemoryReviewQueueStore, MemoryReviewProposal
from brain.state.event_log import EventLog

from .assimilation_store import KnowledgeAssimilationStore
from .manan import reflection_sections
from .maturity import score_knowledge_maturity
from .nididhyasan import implementation_sections
from .schemas import KnowledgeMaturity, MananRecord, NididhyasanRecord, ShravanRecord
from .shravan import intake_sections


def assimilation_uri(stage: str, record_id: str) -> str:
    return f"secondbrain://knowledge/{stage}/{record_id}"


def citation_for_assimilation(
    *,
    stage: str,
    record_id: str,
    text: str,
    source_ref: str | None = None,
    score: float = 1.0,
) -> dict[str, Any]:
    source_path = source_ref or assimilation_uri(stage, record_id)
    evidence = (text or record_id).strip() or record_id
    return Citation(
        chunk_hash=compute_chunk_hash(source_path, evidence),
        source_path=source_path,
        anchor=stage,
        text_span=evidence[:200],
        score=max(0.0, min(1.0, float(score))),
        retrieved_at=now_iso(),
    ).model_dump(mode="json")


def citation_for_shravan(record: ShravanRecord) -> dict[str, Any]:
    return citation_for_assimilation(
        stage="shravan",
        record_id=record.shravan_id,
        text=record.raw_content or record.initial_summary,
        source_ref=record.source.source_ref,
        score=record.source.trust_score,
    )


def citation_for_manan(record: MananRecord) -> dict[str, Any]:
    text = record.resolved_understanding or " ".join(record.core_claims)
    return citation_for_assimilation(
        stage="manan",
        record_id=record.manan_id,
        text=text,
        score=0.85,
    )


def citation_for_nididhyasan(record: NididhyasanRecord) -> dict[str, Any]:
    text = "\n".join(
        str(value)
        for value in [
            record.action.get("title"),
            record.action.get("description"),
            record.practice_loop.get("success_metric"),
        ]
        if value
    )
    return citation_for_assimilation(
        stage="nididhyasan",
        record_id=record.nididhyasan_id,
        text=text,
        score=0.9,
    )


def maturity_payload(store: KnowledgeAssimilationStore, shravan_id: str) -> dict[str, Any]:
    maturity = store.maturity_for_shravan(shravan_id)
    return maturity.model_dump(mode="json") if maturity else {}


def shravan_response_payload(
    store: KnowledgeAssimilationStore,
    record: ShravanRecord,
) -> dict[str, Any]:
    return {
        "record": record.model_dump(mode="json"),
        "intake": intake_sections(record),
        "knowledge_maturity": maturity_payload(store, record.shravan_id),
        "citations": [citation_for_shravan(record)],
        "next_stage": "manan",
    }


def manan_response_payload(
    store: KnowledgeAssimilationStore,
    record: MananRecord,
) -> dict[str, Any]:
    return {
        "record": record.model_dump(mode="json"),
        "reflection": reflection_sections(record),
        "knowledge_maturity": maturity_payload(store, record.linked_shravan_id),
        "citations": [citation_for_manan(record)],
        "next_stage": "nididhyasan",
    }


def nididhyasan_response_payload(
    store: KnowledgeAssimilationStore,
    manan: MananRecord,
    record: NididhyasanRecord,
    *,
    review_proposal: MemoryReviewProposal | None = None,
) -> dict[str, Any]:
    shravan = store.get_shravan(manan.linked_shravan_id)
    maturity = (
        maturity_payload(store, shravan.shravan_id)
        if shravan is not None
        else score_knowledge_maturity(None, manan, record).model_dump(mode="json")
    )
    payload: dict[str, Any] = {
        "record": record.model_dump(mode="json"),
        "implementation": implementation_sections(record),
        "knowledge_maturity": maturity,
        "citations": [citation_for_nididhyasan(record)],
        "next_stage": "lived_memory",
    }
    if review_proposal is not None:
        payload["memory_review_proposal"] = review_proposal.to_dict()
    return payload


def status_payload(store: KnowledgeAssimilationStore, *, limit: int = 10) -> dict[str, Any]:
    summary = store.status_summary()
    recent: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    for record in store.list_shravan(limit=max(1, int(limit))):
        citation = citation_for_shravan(record)
        citations.append(citation)
        recent.append(
            {
                "shravan_id": record.shravan_id,
                "capture_id": record.capture_id,
                "title": record.source.title,
                "source_type": record.source.type,
                "authority": record.source.authority_level.value,
                "maturity": maturity_payload(store, record.shravan_id),
                "citation": citation,
            }
        )
    return {**summary, "recent": recent, "citations": citations}


def review_payload(
    store: KnowledgeAssimilationStore,
    *,
    weekly: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    summary = store.status_summary()
    needs_manan_ids = list(summary["needs_manan"])[: max(1, int(limit))]
    needs_nididhyasan_ids = list(summary["needs_nididhyasan"])[: max(1, int(limit))]

    needs_manan: list[dict[str, Any]] = []
    needs_nididhyasan: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []

    for item_id in needs_manan_ids:
        record = store.get_shravan(item_id)
        if record is None:
            continue
        citation = citation_for_shravan(record)
        citations.append(citation)
        needs_manan.append(
            {
                "shravan_id": record.shravan_id,
                "title": record.source.title,
                "source_type": record.source.type,
                "open_questions": record.open_questions,
                "maturity": maturity_payload(store, record.shravan_id),
                "citation": citation,
            }
        )

    for item_id in needs_nididhyasan_ids:
        record = store.get_manan(item_id)
        if record is None:
            continue
        citation = citation_for_manan(record)
        citations.append(citation)
        needs_nididhyasan.append(
            {
                "manan_id": record.manan_id,
                "shravan_id": record.linked_shravan_id,
                "core_idea": record.core_claims[0]
                if record.core_claims
                else record.resolved_understanding,
                "principles": record.principles,
                "maturity": maturity_payload(store, record.linked_shravan_id),
                "citation": citation,
            }
        )

    return {
        "weekly": weekly,
        "review_prompt": "Which captured ideas became real behavior, design, or execution?",
        "needs_manan": needs_manan,
        "needs_nididhyasan": needs_nididhyasan,
        "suggested_commands": [
            *(f"sb knowledge manan reflect {item}" for item in needs_manan_ids[:3]),
            *(f"sb knowledge nididhyasan implement {item}" for item in needs_nididhyasan_ids[:3]),
        ],
        "citations": citations,
    }


def enqueue_nididhyasan_memory_proposal(
    *,
    db_path: Path,
    event_log: EventLog | None,
    manan: MananRecord,
    nididhyasan: NididhyasanRecord,
    maturity: KnowledgeMaturity | dict[str, Any],
    surface: str,
) -> MemoryReviewProposal:
    maturity_payload_value = (
        maturity.model_dump(mode="json") if isinstance(maturity, KnowledgeMaturity) else maturity
    )
    action_title = str(nididhyasan.action.get("title") or "").strip()
    description = str(nididhyasan.action.get("description") or "").strip()
    statement = action_title or description or manan.resolved_understanding
    if description and description != statement:
        statement = f"{statement}: {description}"
    confidence = max(
        0.5,
        float(maturity_payload_value.get("manan_score") or 0.0),
        float(maturity_payload_value.get("nididhyasan_score") or 0.0),
    )
    proposal = MemoryWriteProposal(
        task_id=f"knowledge_assimilation:{nididhyasan.nididhyasan_id}",
        items=[
            MemoryWriteItem(
                statement=statement,
                memory_type=f"knowledge_{nididhyasan.implementation_type.value}",
                confidence=confidence,
                ttl="P365D",
                provenance=[
                    f"knowledge:manan:{manan.manan_id}",
                    f"knowledge:nididhyasan:{nididhyasan.nididhyasan_id}",
                ],
                scope="long_term",
                requires_user_approval=True,
            )
        ],
    )
    review_store = MemoryReviewQueueStore(db_path, event_log=event_log)
    return review_store.enqueue(
        proposal,
        surface=surface,
        metadata={
            "source": "knowledge_assimilation",
            "manan_id": manan.manan_id,
            "nididhyasan_id": nididhyasan.nididhyasan_id,
            "implementation_type": nididhyasan.implementation_type.value,
            "knowledge_maturity": maturity_payload_value,
        },
    )


__all__ = [
    "assimilation_uri",
    "citation_for_assimilation",
    "citation_for_manan",
    "citation_for_nididhyasan",
    "citation_for_shravan",
    "enqueue_nididhyasan_memory_proposal",
    "manan_response_payload",
    "maturity_payload",
    "nididhyasan_response_payload",
    "review_payload",
    "shravan_response_payload",
    "status_payload",
]
