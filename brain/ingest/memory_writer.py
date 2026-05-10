"""Tier-aware funnel for ingest → long-term-memory writes.

Both ``brain/ingest/distillation.py`` (live capture path) and
``brain/ingest/promoter.py`` (context-refinery promoter path) used to call
``MemoryStore.ltm_add()`` directly with their own threshold logic. This
module collapses both into one writer so:

  - decisions about *which tier* to write to (skip / pending / active /
    knowledge-mirror) live in one place;
  - the dedup-before-write check via ``ltm_existing_hashes()`` happens
    consistently for every callsite;
  - batch writes pay one SQL round-trip for the existence check, not N.

Promoter always passes ``tier_override=MemoryTier.LTM_ACTIVE`` so its
historical "no threshold gate" behaviour is preserved verbatim — the
override path bypasses the floor and only enforces dedup.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from brain.memory import LongTermMemory, MemoryStore, content_hash


class MemoryTier(str, Enum):
    SKIP = "skip"
    WORKING = "working"
    LTM_PENDING = "ltm_pending"
    LTM_ACTIVE = "ltm_active"
    KNOWLEDGE = "knowledge"


@dataclass(frozen=True)
class MemoryThresholds:
    """Floor values used by the writer's decision tree.

    The default floor for ``LTM_ACTIVE`` (0.45) matches the inline
    threshold that distillation used historically. Promoter callers send
    ``tier_override`` and never see these.
    """

    min_for_pending: float = 0.25
    min_for_active: float = 0.45
    min_durability_for_knowledge: float = 0.6


@dataclass(frozen=True)
class MemoryWriteRequest:
    content: str
    category: str
    importance: float = 0.5
    utility: float = 0.0
    trust: float = 0.0
    durability: float = 0.0
    novelty: float = 0.0
    source_type: str = "ingest_pipeline"
    capture_id: str | None = None
    artifact_id: str | None = None
    evidence_refs: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    tier_override: MemoryTier | None = None
    # Deterministic ID for callers (e.g. promoter) that cross-link this
    # row from another table (FactRepository.fact_id, WorkflowRepository
    # .workflow_id). Empty string means "let the store assign one".
    memory_id: str = ""


@dataclass(frozen=True)
class MemoryWriteResult:
    decided_tier: MemoryTier
    memory_id: str | None
    skipped_reason: str | None
    content_hash: str
    pre_existing: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "decided_tier": self.decided_tier.value,
            "memory_id": self.memory_id,
            "skipped_reason": self.skipped_reason,
            "content_hash": self.content_hash,
            "pre_existing": self.pre_existing,
        }


_LTM_TIERS_FROM_OVERRIDE = {
    MemoryTier.LTM_ACTIVE,
    MemoryTier.LTM_PENDING,
    MemoryTier.KNOWLEDGE,
}


class MemoryWriter:
    """Decide → dedup → write → return a structured result.

    Single canonical funnel for ingest writes to long-term memory.
    Distillation calls ``write_many`` with a list; promoter calls
    ``write`` once per repository hit with ``tier_override`` set.
    """

    def __init__(
        self,
        memory_store: MemoryStore,
        *,
        thresholds: MemoryThresholds | None = None,
    ):
        self.memory_store = memory_store
        self.t = thresholds or MemoryThresholds()
        self._batch_existing: set[str] | None = None  # populated only inside write_many

    def write(self, req: MemoryWriteRequest) -> MemoryWriteResult:
        body = (req.content or "").strip()
        if not body:
            return MemoryWriteResult(
                decided_tier=MemoryTier.SKIP,
                memory_id=None,
                skipped_reason="empty",
                content_hash="",
                pre_existing=False,
            )

        h = content_hash(body)

        if req.tier_override is not None:
            override = req.tier_override
            if override is MemoryTier.SKIP or override is MemoryTier.WORKING:
                return MemoryWriteResult(
                    decided_tier=override,
                    memory_id=None,
                    skipped_reason=None,
                    content_hash=h,
                    pre_existing=False,
                )
            if self._is_existing(h):
                return MemoryWriteResult(
                    decided_tier=override,
                    memory_id=None,
                    skipped_reason="already_exists",
                    content_hash=h,
                    pre_existing=True,
                )
            memory_id = self._do_write(req, h, status="active")
            return MemoryWriteResult(
                decided_tier=override,
                memory_id=memory_id,
                skipped_reason=None,
                content_hash=h,
                pre_existing=False,
            )

        floor = min(req.utility, req.trust, req.durability)
        if floor < self.t.min_for_pending:
            return MemoryWriteResult(
                decided_tier=MemoryTier.SKIP,
                memory_id=None,
                skipped_reason="below_threshold",
                content_hash=h,
                pre_existing=False,
            )

        if self._is_existing(h):
            tier = (
                MemoryTier.LTM_ACTIVE if floor >= self.t.min_for_active else MemoryTier.LTM_PENDING
            )
            return MemoryWriteResult(
                decided_tier=tier,
                memory_id=None,
                skipped_reason="already_exists",
                content_hash=h,
                pre_existing=True,
            )

        if floor >= self.t.min_for_active:
            memory_id = self._do_write(req, h, status="active")
            return MemoryWriteResult(
                decided_tier=MemoryTier.LTM_ACTIVE,
                memory_id=memory_id,
                skipped_reason=None,
                content_hash=h,
                pre_existing=False,
            )

        memory_id = self._do_write(req, h, status="pending")
        return MemoryWriteResult(
            decided_tier=MemoryTier.LTM_PENDING,
            memory_id=memory_id,
            skipped_reason=None,
            content_hash=h,
            pre_existing=False,
        )

    def write_many(self, reqs: list[MemoryWriteRequest]) -> list[MemoryWriteResult]:
        if not reqs:
            return []
        # Pay one round-trip for the batch existence check.
        hashes = [content_hash(r.content.strip()) for r in reqs if (r.content or "").strip()]
        try:
            existing = self.memory_store.ltm_existing_hashes(hashes) if hashes else set()
        except Exception:
            existing = set()
        self._batch_existing = set(existing)
        try:
            results: list[MemoryWriteResult] = []
            for r in reqs:
                res = self.write(r)
                # Mark just-written hashes as existing for the remainder
                # of the batch so duplicate content rows in the same
                # batch get pre_existing=True instead of double-writing.
                if res.memory_id is not None and res.content_hash:
                    self._batch_existing.add(res.content_hash)
                results.append(res)
            return results
        finally:
            self._batch_existing = None

    def _is_existing(self, h: str) -> bool:
        if self._batch_existing is not None:
            # Inside ``write_many``: the cache is authoritative for the
            # whole batch (one round-trip up front, plus mid-batch
            # additions), so we never re-query the store per row.
            return h in self._batch_existing
        try:
            return h in self.memory_store.ltm_existing_hashes([h])
        except Exception:
            return False

    def _do_write(
        self,
        req: MemoryWriteRequest,
        h: str,
        *,
        status: str,
    ) -> str:
        metadata = dict(req.metadata)
        if req.artifact_id and "artifact_id" not in metadata:
            metadata["artifact_id"] = req.artifact_id
        if req.capture_id and "capture_id" not in metadata:
            metadata["capture_id"] = req.capture_id
        if req.evidence_refs and "evidence_refs" not in metadata:
            metadata["evidence_refs"] = list(req.evidence_refs)

        mem = LongTermMemory(
            memory_id=req.memory_id or "",
            status=status,
            category=req.category,
            content=req.content.strip(),
            content_hash=h,
            importance=max(0.0, min(1.0, float(req.importance))),
            source_type=req.source_type,
            entities=list(req.entities),
            metadata=metadata,
        )
        created = self.memory_store.ltm_add(mem, dedup=True)
        return created.memory_id


__all__ = [
    "MemoryTier",
    "MemoryThresholds",
    "MemoryWriteRequest",
    "MemoryWriteResult",
    "MemoryWriter",
]
