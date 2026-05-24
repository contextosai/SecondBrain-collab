"""Non-destructive LTM rebuild — SB's port of Anthropic Dreams' rebuild step.

A reorganize cycle reads the live ``MemoryStore``, detects clusters of
near-duplicate active long-term memories, and writes a single
``ReorganizeProposal`` to ``memory_reorg_proposals``. The live LTM is not
modified until a human runs ``sb brain reorganize accept <proposal_id>``,
which calls :meth:`MemoryReorganizer.apply` to enact the proposal's
mutations atomically (best-effort: each mutation is its own transactional
unit, with skipped/failed mutations recorded in the ApplyResult).

Design notes:

* Embedding similarity reuses the SHA-bag-of-words ``_embed_text`` from
  ``brain.intelligence.dreamer``. No new ML dependency, and dedup decisions
  match the existing Dreamer pipeline.
* The default similarity threshold (0.92) is intentionally stricter than the
  Dreamer's 0.85 because a false-merge is dramatically more painful than a
  false-positive insight dedup.
* No LLM is required in v1. When a provider is available the heuristic
  ``new_content`` for ``merge`` mutations falls back to a deterministic
  concatenation of the longest source content + a "merged from N entries"
  footer; the LLM-assisted path is left as a follow-up.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from brain.intelligence.dreamer import _cosine_similarity, _embed_text
from brain.intelligence.models import (
    MUTATION_KIND_DEPRECATE,
    MUTATION_KIND_MERGE,
    ApplyResult,
    MutationOutcome,
    MutationProposal,
    ReorganizeProposal,
)
from brain.intelligence.reorganize_store import ReorganizeProposalStore
from brain.memory.models import LongTermMemory, MemoryLink
from brain.memory.store import MemoryStore, content_hash
from brain.state.event_log import EventLog

logger = logging.getLogger(__name__)


# Floor for similarity considered a "merge candidate". Tuned conservatively;
# overridable via constructor for tests and per-cycle experimentation.
_DEFAULT_REBUILD_DEDUP_THRESHOLD = 0.92

# Mutations + scan caps. Keep proposals small so reviewers can grok them.
_DEFAULT_MAX_LTM_SCAN = 2000
_DEFAULT_MAX_MUTATIONS_PER_PROPOSAL = 100


def _normalize_instructions(instructions: str | None) -> str:
    if not instructions:
        return ""
    cleaned = str(instructions).strip()
    return cleaned[:4096]  # Match Anthropic Dreams' cap.


def _is_static_or_pinned(mem: LongTermMemory) -> bool:
    return bool(mem.is_static) or bool(mem.pinned)


def _merge_content(members: list[LongTermMemory]) -> str:
    """Deterministic merged content for the heuristic path.

    Picks the longest source as the canonical body and appends a footnote
    crediting the other members. Predictable output makes the proposal
    reviewable without re-running the cycle.
    """
    if not members:
        return ""
    longest = max(members, key=lambda m: len(m.content or ""))
    other_ids = [m.memory_id for m in members if m.memory_id != longest.memory_id]
    if not other_ids:
        return longest.content
    footer_ids = ", ".join(other_ids[:5])
    extra = "" if len(other_ids) <= 5 else f" (+{len(other_ids) - 5} more)"
    return (
        f"{longest.content.rstrip()}\n\n"
        f"_(Merged from {len(other_ids) + 1} entries: {longest.memory_id}, {footer_ids}{extra}.)_"
    )


def _dominant_category(members: list[LongTermMemory]) -> str | None:
    if not members:
        return None
    counts: dict[str, int] = {}
    for mem in members:
        counts[mem.category] = counts.get(mem.category, 0) + 1
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _max_importance(members: list[LongTermMemory]) -> float:
    if not members:
        return 0.5
    return max(0.0, min(1.0, max(float(m.importance) for m in members)))


class MemoryReorganizer:
    """Generate and apply reviewable LTM rebuild proposals."""

    def __init__(
        self,
        memory_store: MemoryStore,
        proposal_store: ReorganizeProposalStore,
        *,
        event_log: EventLog | None = None,
        dedup_threshold: float = _DEFAULT_REBUILD_DEDUP_THRESHOLD,
        max_ltm_scan: int = _DEFAULT_MAX_LTM_SCAN,
        max_mutations: int = _DEFAULT_MAX_MUTATIONS_PER_PROPOSAL,
    ) -> None:
        self.memory_store = memory_store
        self.proposal_store = proposal_store
        self.event_log = event_log
        self.dedup_threshold = float(dedup_threshold)
        self.max_ltm_scan = int(max_ltm_scan)
        self.max_mutations = int(max_mutations)

    # ------------------------------------------------------------------
    # propose()
    # ------------------------------------------------------------------

    def propose(
        self,
        *,
        instructions: str | None = None,
        lookback_days: int = 0,
        dry_run: bool = False,
    ) -> ReorganizeProposal:
        """Build a proposal. ``dry_run=True`` returns the proposal without saving.

        ``lookback_days`` is recorded on the proposal for auditing only;
        the scan currently considers all active LTMs (newest first) up to
        ``max_ltm_scan``. A filtered window can be threaded through later
        without changing the proposal shape.
        """
        normalized = _normalize_instructions(instructions)
        rows = self.memory_store.ltm_list(
            status="active",
            sort="recency",
            limit=self.max_ltm_scan,
        )
        scannable = [m for m in rows if not _is_static_or_pinned(m)]

        diagnostics: dict[str, Any] = {
            "ltm_scanned": len(rows),
            "ltm_eligible": len(scannable),
            "clusters_found": 0,
            "dedup_threshold": self.dedup_threshold,
        }

        clusters = self._find_duplicate_clusters(scannable)
        diagnostics["clusters_found"] = len(clusters)

        mutations: list[MutationProposal] = []
        for cluster in clusters:
            if len(mutations) >= self.max_mutations:
                diagnostics["mutation_cap_hit"] = True
                break
            mutations.extend(self._mutations_for_cluster(cluster))

        if not mutations and not diagnostics.get("mutation_cap_hit"):
            diagnostics["reason"] = (
                "No duplicate clusters above threshold "
                f"{self.dedup_threshold:.2f} across {len(scannable)} eligible LTMs."
            )

        proposal = ReorganizeProposal(
            proposal_id="" if not dry_run else f"reorg_dry_{uuid4().hex}",
            status="pending",
            method="heuristic",
            instructions=normalized,
            lookback_days=int(lookback_days),
            mutations=mutations[: self.max_mutations],
            diagnostics=diagnostics,
        )

        if dry_run:
            return proposal
        return self.proposal_store.save(proposal)

    # ------------------------------------------------------------------
    # apply()
    # ------------------------------------------------------------------

    def apply(self, proposal_id: str) -> ApplyResult:
        """Apply a pending proposal's mutations and mark it accepted.

        Each mutation runs independently — a failure on one does not roll
        back others, since SB's LTM primitives already commit per-call.
        Per-mutation outcomes are recorded so reviewers can see what
        landed vs. what was skipped vs. what errored.
        """
        proposal = self.proposal_store.get(proposal_id)
        if proposal is None:
            raise ValueError(f"Proposal not found: {proposal_id}")
        if proposal.status != "pending":
            raise ValueError(
                f"Proposal {proposal_id} is {proposal.status}; only pending proposals can be applied."
            )

        outcomes: list[MutationOutcome] = []
        applied = skipped = failed = 0
        for mutation in proposal.mutations:
            outcome = self._apply_one(mutation)
            outcomes.append(outcome)
            if outcome.status == "applied":
                applied += 1
            elif outcome.status == "skipped":
                skipped += 1
            else:
                failed += 1

        result = ApplyResult(
            proposal_id=proposal_id,
            applied=applied,
            skipped=skipped,
            failed=failed,
            outcomes=outcomes,
        )
        self.proposal_store.mark_accepted(proposal_id, result)
        return result

    # ------------------------------------------------------------------
    # Detection helpers
    # ------------------------------------------------------------------

    def _find_duplicate_clusters(
        self, memories: list[LongTermMemory]
    ) -> list[list[LongTermMemory]]:
        """Cluster active LTMs by cosine similarity ≥ ``dedup_threshold``.

        Greedy single-link clustering: each memory either joins the first
        existing cluster whose head exceeds the threshold or starts a new
        cluster. Good enough for the typical scale (~hundreds of active
        LTMs) and predictable for reviewers.
        """
        if not memories:
            return []
        embeddings: list[list[float]] = [_embed_text(self._embedding_text(m)) for m in memories]
        cluster_indices: list[list[int]] = []
        cluster_heads: list[list[float]] = []
        for idx, vec in enumerate(embeddings):
            placed = False
            for ci, head_vec in enumerate(cluster_heads):
                if _cosine_similarity(vec, head_vec) >= self.dedup_threshold:
                    cluster_indices[ci].append(idx)
                    placed = True
                    break
            if not placed:
                cluster_indices.append([idx])
                cluster_heads.append(vec)

        clusters: list[list[LongTermMemory]] = []
        for indices in cluster_indices:
            if len(indices) < 2:
                continue
            clusters.append([memories[i] for i in indices])
        # Largest clusters first so the most impactful mutations sort to the top.
        clusters.sort(key=lambda c: (-len(c), c[0].memory_id))
        return clusters

    @staticmethod
    def _embedding_text(mem: LongTermMemory) -> str:
        # Category + content gives the embedding some structural signal so two
        # entries that share text but differ in category are less likely to
        # collapse into the same cluster.
        return f"{mem.category} {mem.content}".strip()

    def _mutations_for_cluster(self, cluster: list[LongTermMemory]) -> list[MutationProposal]:
        """Convert a duplicate cluster into one merge mutation.

        Future kinds (supersede on contradiction, deprecate on stale-only
        clusters) plug in here.
        """
        if len(cluster) < 2:
            return []
        merged_content = _merge_content(cluster)
        return [
            MutationProposal(
                mutation_id=f"mut_{uuid4().hex}",
                kind=MUTATION_KIND_MERGE,
                source_memory_ids=[m.memory_id for m in cluster],
                new_content=merged_content,
                new_category=_dominant_category(cluster),
                reason=f"Merged {len(cluster)} near-duplicate entries (cosine ≥ {self.dedup_threshold:.2f}).",
                metadata={
                    "source_categories": sorted({m.category for m in cluster}),
                    "max_importance": _max_importance(cluster),
                },
            )
        ]

    # ------------------------------------------------------------------
    # Mutation application
    # ------------------------------------------------------------------

    def _apply_one(self, mutation: MutationProposal) -> MutationOutcome:
        try:
            if mutation.kind == MUTATION_KIND_MERGE:
                return self._apply_merge(mutation)
            if mutation.kind == MUTATION_KIND_DEPRECATE:
                return self._apply_deprecate(mutation)
            # MUTATION_KIND_SUPERSEDE etc. would land here.
            return MutationOutcome(
                mutation_id=mutation.mutation_id,
                kind=mutation.kind,
                status="failed",
                error=f"Unknown mutation kind: {mutation.kind}",
            )
        except Exception as exc:  # noqa: BLE001 — record then continue
            logger.exception("Mutation %s failed", mutation.mutation_id)
            return MutationOutcome(
                mutation_id=mutation.mutation_id,
                kind=mutation.kind,
                status="failed",
                error=str(exc),
            )

    def _apply_merge(self, mutation: MutationProposal) -> MutationOutcome:
        if len(mutation.source_memory_ids) < 2:
            return MutationOutcome(
                mutation_id=mutation.mutation_id,
                kind=mutation.kind,
                status="skipped",
                skip_reason="merge requires >=2 source memory ids",
            )

        sources = [self.memory_store.ltm_get(mid) for mid in mutation.source_memory_ids]
        live_sources = [s for s in sources if s is not None and s.status == "active"]
        if len(live_sources) < 2:
            return MutationOutcome(
                mutation_id=mutation.mutation_id,
                kind=mutation.kind,
                status="skipped",
                skip_reason="fewer than 2 sources still active (already deprecated/forgotten)",
                affected_memory_ids=[s.memory_id for s in live_sources],
            )

        category = mutation.new_category or _dominant_category(live_sources) or "general"
        content = mutation.new_content or _merge_content(live_sources)
        importance = _max_importance(live_sources)

        new_mem = LongTermMemory(
            memory_id="",
            status="active",
            category=category,
            content=content,
            content_hash=content_hash(content),
            importance=importance,
            source_type="reorganized",
            entities=sorted({e for s in live_sources for e in s.entities}),
            metadata={
                "reorganized_from": [s.memory_id for s in live_sources],
                "reorganized_mutation_id": mutation.mutation_id,
            },
        )
        # dedup=False so a content hash collision with one of the sources
        # doesn't cause us to silently no-op and skip the deprecate step.
        created = self.memory_store.ltm_add(new_mem, dedup=False)

        for source in live_sources:
            self.memory_store.link_add(
                MemoryLink(
                    link_id="",
                    from_id=source.memory_id,
                    to_id=created.memory_id,
                    link_type="merged_into",
                    metadata={"mutation_id": mutation.mutation_id},
                )
            )
            self.memory_store.ltm_deprecate(
                source.memory_id,
                reason=mutation.reason
                or f"Merged into {created.memory_id} by reorg {mutation.mutation_id}",
            )

        return MutationOutcome(
            mutation_id=mutation.mutation_id,
            kind=mutation.kind,
            status="applied",
            created_memory_id=created.memory_id,
            affected_memory_ids=[s.memory_id for s in live_sources],
        )

    def _apply_deprecate(self, mutation: MutationProposal) -> MutationOutcome:
        if not mutation.source_memory_ids:
            return MutationOutcome(
                mutation_id=mutation.mutation_id,
                kind=mutation.kind,
                status="skipped",
                skip_reason="deprecate requires a source memory id",
            )
        target_id = mutation.source_memory_ids[0]
        current = self.memory_store.ltm_get(target_id)
        if current is None:
            return MutationOutcome(
                mutation_id=mutation.mutation_id,
                kind=mutation.kind,
                status="skipped",
                skip_reason=f"memory {target_id} not found",
            )
        if current.status != "active":
            return MutationOutcome(
                mutation_id=mutation.mutation_id,
                kind=mutation.kind,
                status="skipped",
                skip_reason=f"memory {target_id} already {current.status}",
                affected_memory_ids=[target_id],
            )
        self.memory_store.ltm_deprecate(target_id, reason=mutation.reason or "reorganized")
        return MutationOutcome(
            mutation_id=mutation.mutation_id,
            kind=mutation.kind,
            status="applied",
            affected_memory_ids=[target_id],
        )
