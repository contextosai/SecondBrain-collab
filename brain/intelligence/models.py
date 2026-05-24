"""Typed data models for the intelligence subsystem."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Insight:
    insight_id: str
    status: str
    insight_type: str
    title: str
    content: str
    content_hash: str
    importance: float = 0.5
    source_episode_ids: list[str] = field(default_factory=list)
    source_memory_ids: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "insight_id": self.insight_id,
            "status": self.status,
            "insight_type": self.insight_type,
            "title": self.title,
            "content": self.content,
            "content_hash": self.content_hash,
            "importance": self.importance,
            "source_episode_ids": list(self.source_episode_ids),
            "source_memory_ids": list(self.source_memory_ids),
            "entities": list(self.entities),
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class FeedbackRecord:
    feedback_id: str
    feedback_type: str
    context_summary: str
    correction: str
    session_id: str | None = None
    turn_id: str | None = None
    original_response: str = ""
    applied: bool = False
    strategy_adjustment: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "feedback_id": self.feedback_id,
            "feedback_type": self.feedback_type,
            "context_summary": self.context_summary,
            "correction": self.correction,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "original_response": self.original_response,
            "applied": self.applied,
            "strategy_adjustment": self.strategy_adjustment,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class DreamReport:
    dry_run: bool
    lookback_days: int
    proposed: list[Insight] = field(default_factory=list)
    created_ids: list[str] = field(default_factory=list)
    dedup_hits: int = 0
    promoted_to_ltm: int = 0
    method: str = "heuristic"
    diagnostics: dict[str, Any] = field(default_factory=dict)
    instructions: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "lookback_days": self.lookback_days,
            "proposed": [i.to_dict() for i in self.proposed],
            "created_ids": list(self.created_ids),
            "dedup_hits": self.dedup_hits,
            "promoted_to_ltm": self.promoted_to_ltm,
            "method": self.method,
            "diagnostics": dict(self.diagnostics),
            "instructions": self.instructions,
        }


@dataclass(frozen=True)
class StrategyAdjustment:
    feedback_id: str
    rule: str
    scope: str = "global"
    confidence: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "feedback_id": self.feedback_id,
            "rule": self.rule,
            "scope": self.scope,
            "confidence": self.confidence,
        }


# ---------------------------------------------------------------------------
# Memory reorganization (non-destructive LTM rebuild).
# Mirrors Anthropic Dreams' rebuild semantic: a proposal describes a set of
# mutations against the live LTM (merge similar entries, supersede stale
# ones, deprecate redundant ones). Mutations only apply when the user
# explicitly accepts the proposal.
# ---------------------------------------------------------------------------


# Allowed mutation kinds. Centralised so the store, CLI, and tests share one
# source of truth.
MUTATION_KIND_MERGE = "merge"
MUTATION_KIND_SUPERSEDE = "supersede"
MUTATION_KIND_DEPRECATE = "deprecate"
MUTATION_KINDS = (MUTATION_KIND_MERGE, MUTATION_KIND_SUPERSEDE, MUTATION_KIND_DEPRECATE)


@dataclass(frozen=True)
class MutationProposal:
    """One atomic proposed change against the live LTM.

    ``kind`` decides which fields are meaningful:

    - ``merge``     — ``source_memory_ids`` (>=2) are collapsed into a new
                      LTM whose content is ``new_content`` and whose
                      category falls back to the most common source
                      category if not set explicitly. Originals are
                      deprecated and linked via ``merged_into``.
    - ``supersede`` — the single ``source_memory_ids[0]`` is replaced by
                      ``new_content`` via ``MemoryStore.ltm_supersede``.
    - ``deprecate`` — the single ``source_memory_ids[0]`` is marked
                      deprecated with ``reason``.
    """

    mutation_id: str
    kind: str
    source_memory_ids: list[str] = field(default_factory=list)
    new_content: str = ""
    new_category: str | None = None
    reason: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mutation_id": self.mutation_id,
            "kind": self.kind,
            "source_memory_ids": list(self.source_memory_ids),
            "new_content": self.new_content,
            "new_category": self.new_category,
            "reason": self.reason,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "MutationProposal":
        return cls(
            mutation_id=str(payload.get("mutation_id", "")),
            kind=str(payload.get("kind", "")),
            source_memory_ids=[str(v) for v in payload.get("source_memory_ids") or []],
            new_content=str(payload.get("new_content", "") or ""),
            new_category=(
                str(payload["new_category"]) if payload.get("new_category") is not None else None
            ),
            reason=str(payload.get("reason", "") or ""),
            metadata=dict(payload.get("metadata") or {}),
        )


@dataclass(frozen=True)
class ReorganizeProposal:
    """A reviewable rebuild of the LTM.

    Status transitions are linear: pending → accepted | rejected. Once a
    proposal leaves ``pending`` it cannot be re-applied; generate a fresh
    proposal instead.
    """

    proposal_id: str
    status: str = "pending"
    method: str = "heuristic"
    instructions: str = ""
    lookback_days: int = 0
    mutations: list[MutationProposal] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    apply_result: dict[str, Any] | None = None
    rejection_reason: str = ""
    created_at: str | None = None
    updated_at: str | None = None
    applied_at: str | None = None

    @property
    def mutation_count(self) -> int:
        return len(self.mutations)

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "status": self.status,
            "method": self.method,
            "instructions": self.instructions,
            "lookback_days": self.lookback_days,
            "mutations": [m.to_dict() for m in self.mutations],
            "mutation_count": self.mutation_count,
            "diagnostics": dict(self.diagnostics),
            "apply_result": (dict(self.apply_result) if self.apply_result is not None else None),
            "rejection_reason": self.rejection_reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "applied_at": self.applied_at,
        }


@dataclass(frozen=True)
class MutationOutcome:
    """One mutation's result after `MemoryReorganizer.apply()`."""

    mutation_id: str
    kind: str
    status: str  # applied|skipped|failed
    created_memory_id: str | None = None
    affected_memory_ids: list[str] = field(default_factory=list)
    error: str = ""
    skip_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "mutation_id": self.mutation_id,
            "kind": self.kind,
            "status": self.status,
            "created_memory_id": self.created_memory_id,
            "affected_memory_ids": list(self.affected_memory_ids),
            "error": self.error,
            "skip_reason": self.skip_reason,
        }


@dataclass(frozen=True)
class ApplyResult:
    """Aggregate result returned by `MemoryReorganizer.apply()`."""

    proposal_id: str
    applied: int = 0
    skipped: int = 0
    failed: int = 0
    outcomes: list[MutationOutcome] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "applied": self.applied,
            "skipped": self.skipped,
            "failed": self.failed,
            "outcomes": [o.to_dict() for o in self.outcomes],
        }
