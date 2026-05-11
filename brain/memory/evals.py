"""Deterministic evals for the governed memory flywheel."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brain.memory.governance import (
    effective_memory_confidence,
    has_explicit_confidence,
    memory_provenance,
)
from brain.memory.store import MemoryStore


@dataclass(frozen=True)
class MemoryGovernanceEvalReport:
    """Summary of memory-governance health metrics."""

    total_long_term: int
    provenance_coverage: float
    confidence_coverage: float
    stale_active_count: int
    contradiction_link_count: int
    unresolved_contradiction_count: int
    pending_review_count: int = 0
    sleep_time_pending_count: int = 0
    issues: list[dict[str, Any]] = field(default_factory=list)

    @property
    def score(self) -> float:
        penalties = 0.0
        penalties += max(0.0, 0.9 - self.provenance_coverage) * 0.35
        penalties += max(0.0, 0.9 - self.confidence_coverage) * 0.25
        penalties += min(0.25, self.unresolved_contradiction_count * 0.05)
        penalties += min(0.15, self.stale_active_count * 0.01)
        return round(max(0.0, 1.0 - penalties), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "total_long_term": self.total_long_term,
            "provenance_coverage": self.provenance_coverage,
            "confidence_coverage": self.confidence_coverage,
            "stale_active_count": self.stale_active_count,
            "contradiction_link_count": self.contradiction_link_count,
            "unresolved_contradiction_count": self.unresolved_contradiction_count,
            "pending_review_count": self.pending_review_count,
            "sleep_time_pending_count": self.sleep_time_pending_count,
            "issues": list(self.issues),
        }


def evaluate_memory_governance(
    store: MemoryStore,
    *,
    review_store: Any | None = None,
    limit: int = 50000,
    stale_confidence_threshold: float = 0.35,
) -> MemoryGovernanceEvalReport:
    """Run local deterministic checks over the memory ledger."""

    memories = store.ltm_list(status=None, category=None, sort="created", limit=limit)
    total = len(memories)
    if total == 0:
        pending_reviews, sleep_time_pending = _pending_review_counts(review_store)
        return MemoryGovernanceEvalReport(
            total_long_term=0,
            provenance_coverage=1.0,
            confidence_coverage=1.0,
            stale_active_count=0,
            contradiction_link_count=0,
            unresolved_contradiction_count=0,
            pending_review_count=pending_reviews,
            sleep_time_pending_count=sleep_time_pending,
        )

    provenance_ok = 0
    confidence_ok = 0
    stale_active = 0
    issues: list[dict[str, Any]] = []
    active_ids: set[str] = set()

    for memory in memories:
        if memory.status == "active" and not memory.is_forgotten:
            active_ids.add(memory.memory_id)
        provenance = memory_provenance(memory)
        if provenance["has_strict_provenance"]:
            provenance_ok += 1
        else:
            issues.append(
                {
                    "kind": "missing_provenance",
                    "memory_id": memory.memory_id,
                    "message": "Memory lacks source refs, evidence, trace/run, proposal, or episode provenance.",  # noqa: E501
                }
            )

        if has_explicit_confidence(memory):
            confidence_ok += 1
        else:
            issues.append(
                {
                    "kind": "missing_confidence",
                    "memory_id": memory.memory_id,
                    "message": "Memory confidence is inferred from importance.",
                }
            )

        effective = effective_memory_confidence(memory)
        if (
            memory.status == "active"
            and not memory.pinned
            and not memory.is_static
            and effective < stale_confidence_threshold
        ):
            stale_active += 1
            issues.append(
                {
                    "kind": "low_decayed_confidence",
                    "memory_id": memory.memory_id,
                    "effective_confidence": effective,
                    "message": "Active memory has decayed below the confidence threshold.",
                }
            )

    contradiction_links = store.link_list(link_type="contradicts")
    unresolved = [
        link
        for link in contradiction_links
        if link.from_id in active_ids and link.to_id in active_ids
    ]
    for link in unresolved:
        issues.append(
            {
                "kind": "unresolved_contradiction",
                "from_id": link.from_id,
                "to_id": link.to_id,
                "message": "Both sides of a contradiction link are still active.",
            }
        )

    pending_reviews, sleep_time_pending = _pending_review_counts(review_store)
    return MemoryGovernanceEvalReport(
        total_long_term=total,
        provenance_coverage=round(provenance_ok / total, 4),
        confidence_coverage=round(confidence_ok / total, 4),
        stale_active_count=stale_active,
        contradiction_link_count=len(contradiction_links),
        unresolved_contradiction_count=len(unresolved),
        pending_review_count=pending_reviews,
        sleep_time_pending_count=sleep_time_pending,
        issues=issues[:100],
    )


def _pending_review_counts(review_store: Any | None) -> tuple[int, int]:
    if review_store is None:
        return 0, 0
    try:
        pending = review_store.list(status="pending_review", limit=5000)
    except Exception:
        return 0, 0
    sleep_time = 0
    for row in pending:
        metadata = getattr(row, "metadata", {}) or {}
        if str(metadata.get("source") or "") == "sleep_time":
            sleep_time += 1
    return len(pending), sleep_time
