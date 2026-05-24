"""Antahkarana-informed review helpers for Company Brain evidence."""

from __future__ import annotations

from brain.antahkarana.buddhi.contradiction import ContradictionDetector
from brain.antahkarana.buddhi.decision_memo import DecisionMemoGenerator

from .models import CompanyBrainEvidenceReview, CompanyBrainSearchHit


def review_company_brain_hits(
    query: str,
    hits: list[CompanyBrainSearchHit],
    *,
    min_confidence: float = 0.2,
) -> CompanyBrainEvidenceReview:
    """Review evidence hits using focused Antahkarana components.

    This deliberately avoids the full cognitive loop and shared state stores.
    It reuses Buddhi's deterministic contradiction detector and decision memo
    renderer to make Company Brain answers auditable from their local evidence.
    """
    evidence_count = sum(len(hit.evidence_receipts) for hit in hits)
    source_count = len(
        {
            receipt.source_path or receipt.source_uri
            for hit in hits
            for receipt in hit.evidence_receipts
            if receipt.source_path or receipt.source_uri
        }
    )
    confidence = _confidence(hits, evidence_count=evidence_count)
    contradictions = [
        {
            "kind": item.kind,
            "item_a": item.item_a,
            "item_b": item.item_b,
            "description": item.description,
        }
        for item in ContradictionDetector().find(_context_items(hits))
    ]
    concerns: list[str] = []
    if not hits:
        concerns.append("no_company_brain_hits")
    if evidence_count == 0:
        concerns.append("no_evidence_receipts")
    if confidence < min_confidence:
        concerns.append("low_confidence")
    if contradictions:
        concerns.append("contradictions_detected")

    approved = (
        bool(hits) and evidence_count > 0 and confidence >= min_confidence and not contradictions
    )
    memo = DecisionMemoGenerator().generate(
        query,
        {
            "strategy": "direct_answer" if approved else "search_more",
            "confidence": confidence,
            "contradictions": contradictions,
            "steps": _review_steps(approved, contradictions, evidence_count),
        },
    )
    return CompanyBrainEvidenceReview(
        approved=approved,
        confidence=round(confidence, 4),
        evidence_count=evidence_count,
        source_count=source_count,
        concern_count=len(concerns),
        concerns=concerns,
        contradictions=contradictions,
        decision_memo=memo.render(),
    )


def _context_items(hits: list[CompanyBrainSearchHit]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for hit in hits:
        atom = hit.atom
        text = atom.statement or atom.content or atom.title
        source = atom.atom_id
        if hit.evidence_receipts:
            receipt = hit.evidence_receipts[0]
            source = receipt.source_path or receipt.source_uri or receipt.receipt_id
        items.append(
            {
                "id": atom.atom_id,
                "topic": atom.title,
                "title": atom.title,
                "source": source,
                "content": text,
                "text": text,
            }
        )
    return items


def _confidence(hits: list[CompanyBrainSearchHit], *, evidence_count: int) -> float:
    if not hits:
        return 0.0
    hit_score = sum(max(0.0, min(1.0, hit.score)) for hit in hits) / len(hits)
    evidence_signal = min(1.0, evidence_count / max(1, len(hits)))
    return max(0.0, min(1.0, (hit_score * 0.75) + (evidence_signal * 0.25)))


def _review_steps(
    approved: bool,
    contradictions: list[dict[str, str]],
    evidence_count: int,
) -> list[str]:
    if approved:
        return ["answer_with_citations", "preserve_evidence_receipts"]
    steps = ["gather_more_company_brain_evidence"]
    if evidence_count == 0:
        steps.append("ingest_sources_with_receipts")
    if contradictions:
        steps.append("resolve_conflicting_company_sources")
    return steps
