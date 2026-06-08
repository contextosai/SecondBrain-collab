"""Hybrid memory retrieval and context formatting."""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timezone
from typing import Any

from brain.config import get_settings
from brain.memory.governance import build_memory_use_rationale, effective_memory_confidence
from brain.memory.models import (
    LongTermMemory,
    MemoryContext,
    MemorySearchResult,
    RecallManifest,
    RecallManifestEntry,
    SourceEvidenceSearchResult,
    SourceEvidenceUnit,
    WorkingMemoryItem,
    compute_recall_metrics,
    freshness_fraction,
    normalize_situation,
    situation_match,
    ttl_for_domain,
)
from brain.memory.policy import MemoryPolicy
from brain.memory.scoring import rrf_fuse
from brain.memory.store import MemoryStore
from brain.providers.embedding_factory import build_embedding_backend

from .retriever_common import (
    MemoryRetrievalMode,
    SemanticCandidate,
    SourceEvidenceSemanticCandidate,
    _estimate_tokens,
    _parse_iso,
    _TurnCache,
)
from .retriever_scoring import MemoryRetrieverScoringMixin
from .semantic_index import MemorySemanticIndex, SourceEvidenceSemanticIndex
from .source_evidence_retriever import SourceEvidenceRetriever

# Weight for the trust-feedback term in ranking. The term is centred on the
# neutral prior (mem.trust_score - 0.5), so an unrated memory contributes 0 and
# ranks exactly as before feedback existed. A fully-trusted memory gains at most
# +_TRUST_WEIGHT/2 and a fully-distrusted one loses the same — enough to break
# ties and gradually surface useful memories without overriding relevance.
_TRUST_WEIGHT = 0.20

# Weight for the situation-match term. Centred on the neutral 0.5 (see
# situation_match), so a situation-free retrieval or an unsituated memory
# contributes 0 and ranks as before. A perfectly-matched situation gains
# +_SITUATION_WEIGHT/2 and a conflicting one loses the same — a strong signal
# (the article's core claim: situation should reshape recall) without overriding
# raw relevance.
_SITUATION_WEIGHT = 0.25

# Penalty weight for domain-aware freshness — the soft half of the article's
# "freshness(age, domain_ttl)". Applies ONLY to volatile-domain memories (those
# with a domain TTL): the penalty grows from 0 (fresh) to _FRESHNESS_WEIGHT (at
# TTL), so they fade in ranking as they approach hard expiry. Stable domains have
# no TTL → zero penalty → ranking unchanged.
_FRESHNESS_WEIGHT = 0.15

__all__ = [
    "MemoryRetrievalMode",
    "MemoryRetriever",
    "MemorySemanticIndex",
    "SemanticCandidate",
    "SourceEvidenceRetriever",
    "SourceEvidenceSemanticCandidate",
    "SourceEvidenceSemanticIndex",
    "build_embedding_backend",
]


class MemoryRetriever(MemoryRetrieverScoringMixin):
    """Hybrid retriever that blends semantic + FTS scores and formats prompt context."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        policy: MemoryPolicy,
        semantic_index: MemorySemanticIndex | None = None,
        source_evidence_retriever: SourceEvidenceRetriever | None = None,
        token_budget: int = 800,
        topk_semantic: int = 30,
        topk_fts: int = 30,
        source_evidence_top_k: int = 4,
        turn_cache_size: int = 100,
        query_expansion_enabled: bool | None = None,
        query_expansion_max_variants: int | None = None,
        query_expansion_llm: Any | None = None,
        adaptive_top_k: bool | None = None,
    ):
        self.store = store
        self.policy = policy
        self.semantic_index = semantic_index
        if source_evidence_retriever is None:
            source_index = (
                store.source_evidence_index
                if isinstance(store.source_evidence_index, SourceEvidenceSemanticIndex)
                else None
            )
            source_evidence_retriever = SourceEvidenceRetriever(
                store,
                semantic_index=source_index,
                topk_semantic=topk_semantic,
                topk_fts=topk_fts,
            )
        self.source_evidence_retriever = source_evidence_retriever
        self.token_budget = token_budget
        self.topk_semantic = topk_semantic
        self.topk_fts = topk_fts
        self.source_evidence_top_k = max(0, int(source_evidence_top_k))
        self._turn_cache = _TurnCache(maxsize=turn_cache_size)
        self._scope_memory_cache: dict[tuple[str, ...], list[LongTermMemory]] = {}
        self._memory_terms_cache: dict[tuple[str, str], set[str]] = {}

        # Query expansion + adaptive top-k pull defaults from settings when
        # not provided explicitly so test fixtures and CLI overrides behave
        # consistently.
        try:
            settings = get_settings()
            ret = settings.retrieval
        except Exception:  # pragma: no cover - settings not available in some unit tests
            ret = None
        self._query_expansion_enabled = (
            query_expansion_enabled
            if query_expansion_enabled is not None
            else (getattr(ret, "query_expansion_enabled", False) if ret else False)
        )
        self._query_expansion_max_variants = int(
            query_expansion_max_variants
            if query_expansion_max_variants is not None
            else (getattr(ret, "query_expansion_max_variants", 3) if ret else 3)
        )
        self._query_expansion_llm = query_expansion_llm
        self._adaptive_top_k = (
            adaptive_top_k
            if adaptive_top_k is not None
            else (getattr(ret, "adaptive_top_k", False) if ret else False)
        )

    def search(
        self,
        query: str,
        *,
        top_k: int = 12,
        category: str | None = None,
        status: str | None = None,
        fusion: str = "weighted",
    ) -> list[MemorySearchResult]:
        """Hybrid search across semantic + FTS.

        ``fusion`` selects how the two retrievers are combined:
          - ``weighted`` (default): max-of-scores, then sorted by raw score.
            Preserves prior behavior.
          - ``rrf``: Reciprocal Rank Fusion over the per-retriever ranks
            (``k=60``). Rank-based, so it is robust to score-scale
            differences between semantic cosine and adaptive BM25.
        """
        allowed_statuses = [status] if status else self._allowed_statuses()

        semantic_results: list[MemorySearchResult] = []
        if self.semantic_index is not None:
            for candidate in self.semantic_index.search(
                query,
                top_k=self.topk_semantic,
                category=category,
                statuses=allowed_statuses,
            ):
                mem = self.store.ltm_get(candidate.memory_id)
                if mem is None or not self._is_live(mem):
                    continue
                semantic_results.append(
                    MemorySearchResult(
                        memory_id=mem.memory_id,
                        score=max(0.0, min(1.0, candidate.score)),
                        source="semantic",
                        content=mem.content,
                        category=mem.category,
                        status=mem.status,
                        reason="semantic similarity",
                    )
                )

        fts_results: list[MemorySearchResult] = []
        for candidate_status in allowed_statuses:
            for r in self.store.ltm_search_fts(
                query,
                top_k=self.topk_fts,
                category=category,
                status=candidate_status,
            ):
                mem = self.store.ltm_get(r.memory_id)
                if mem is None or not self._is_live(mem):
                    continue
                fts_results.append(r)

        by_id: dict[str, MemorySearchResult] = {}
        for row in semantic_results + fts_results:
            existing = by_id.get(row.memory_id)
            if existing is None or row.score > existing.score:
                by_id[row.memory_id] = row

        if fusion.lower() == "rrf":
            sem_ranked = [r.memory_id for r in semantic_results]
            fts_ranked = [r.memory_id for r in fts_results]
            fused = rrf_fuse([sem_ranked, fts_ranked])
            normalizer = fused[0][1] if fused else 0.0
            for memory_id, raw_score in fused:
                if memory_id not in by_id:
                    continue
                norm = raw_score / normalizer if normalizer > 0 else raw_score
                row = by_id[memory_id]
                by_id[memory_id] = MemorySearchResult(
                    memory_id=row.memory_id,
                    score=max(0.0, min(1.0, norm)),
                    source="rrf",
                    content=row.content,
                    category=row.category,
                    status=row.status,
                    reason="rrf fusion",
                )

        graph_scores, graph_reasons = self._linked_candidate_scores(
            {memory_id: row.score for memory_id, row in by_id.items()},
            allowed_statuses,
        )
        for memory_id, score in graph_scores.items():
            if memory_id in by_id:
                continue
            mem = self.store.ltm_get(memory_id)
            if mem is None or not self._is_live(mem):
                continue
            if category and mem.category != category:
                continue
            if mem.status not in allowed_statuses:
                continue
            by_id[memory_id] = MemorySearchResult(
                memory_id=mem.memory_id,
                score=score,
                source="graph",
                content=mem.content,
                category=mem.category,
                status=mem.status,
                reason=graph_reasons.get(mem.memory_id, "linked memory"),
            )

        merged = sorted(by_id.values(), key=lambda item: (-item.score, item.memory_id))
        return merged[: max(1, int(top_k))]

    def retrieve_for_context(
        self,
        query: str,
        *,
        session_id: str,
        top_k: int = 12,
        mode: MemoryRetrievalMode = "full",
        use_cache: bool = True,
        metadata_filter: dict[str, Any] | None = None,
        memory_scope_ids: set[str] | None = None,
        situation: dict[str, Any] | None = None,
    ) -> MemoryContext:
        """Retrieve and format memory context for LLM injection.

        Args:
            query:      Search query (ignored in "profile" mode).
            session_id: Used for working memory lookup and cache keying.
            top_k:      Maximum LTM entries to include.
            mode:       "profile" — static+dynamic only; "query" — search only;
                        "full" — both combined (default).
            use_cache:  Return cached text for the same (session, mode, query)
                        triple without re-querying the stores.
            metadata_filter:
                        Optional exact-match scope over long-term memory
                        metadata. Use this when the caller has a hard boundary
                        such as a user, workspace, or benchmark conversation.
            memory_scope_ids:
                        Optional exact set of long-term memory ids that may be
                        returned. This is the fastest hard-scope path when the
                        caller already knows the allowed ids.
            situation:  Optional current-situation facets (purpose, domain,
                        risk_class, operating_window). Memories are ranked higher
                        when their situation_index agrees and lower when it
                        conflicts; omitting it leaves ranking unchanged.
        """
        memory_scope = set(memory_scope_ids or set())
        current_situation = normalize_situation(situation)
        # --- Per-turn cache check ---
        cache_query = query
        if metadata_filter:
            cache_query = (
                f"{query}\n@metadata_filter:{self._metadata_filter_cache_key(metadata_filter)}"
            )
        if memory_scope:
            cache_query = (
                f"{cache_query}\n@memory_scope:{len(memory_scope)}:"
                f"{self._memory_scope_cache_digest(memory_scope)}"
            )
        if current_situation:
            situation_key = ",".join(
                f"{facet}={current_situation[facet]}" for facet in sorted(current_situation)
            )
            cache_query = f"{cache_query}\n@situation:{situation_key}"
        cache_key = _TurnCache.make_key(session_id, mode, cache_query)
        if use_cache:
            cached = self._turn_cache.get(cache_key)
            if cached is not None:
                return cached

        allowed_statuses = self._allowed_statuses()

        # --- Score candidates (skip in profile-only mode) ---
        semantic_scores: dict[str, float] = {}
        fts_scores: dict[str, float] = {}
        semantic_fetch_k = self._scoped_fetch_k(self.topk_semantic, top_k, metadata_filter)
        fts_fetch_k = self._scoped_fetch_k(self.topk_fts, top_k, metadata_filter)

        if mode != "profile":
            if self.semantic_index is not None:
                # Optional LLM-driven query expansion: embed each variant,
                # max-merge per memory_id (cheap proxy for RRF over a small
                # variant count). Disabled for short factual queries to avoid
                # latency / drift.
                queries_to_search = self._expanded_queries(query)
                for q_variant in queries_to_search:
                    for candidate in self.semantic_index.search(
                        q_variant,
                        top_k=semantic_fetch_k,
                        statuses=allowed_statuses,
                    ):
                        semantic_scores[candidate.memory_id] = max(
                            semantic_scores.get(candidate.memory_id, 0.0),
                            max(0.0, min(1.0, candidate.score)),
                        )

            fts_memory_scope = memory_scope if memory_scope and len(memory_scope) <= 900 else None
            for status in allowed_statuses:
                for candidate in self.store.ltm_search_fts(
                    query,
                    top_k=fts_fetch_k,
                    status=status,
                    memory_ids=fts_memory_scope,
                ):
                    fts_scores[candidate.memory_id] = max(
                        fts_scores.get(candidate.memory_id, 0.0),
                        max(0.0, min(1.0, candidate.score)),
                    )

        union_ids = set(semantic_scores) | set(fts_scores)
        graph_scores: dict[str, float] = {}
        graph_reasons: dict[str, str] = {}
        if mode != "profile":
            graph_scores, graph_reasons = self._linked_candidate_scores(
                {
                    memory_id: max(
                        semantic_scores.get(memory_id, 0.0),
                        fts_scores.get(memory_id, 0.0),
                    )
                    for memory_id in union_ids
                },
                allowed_statuses,
            )

        # In profile-only mode, load all pinned + static memories regardless of
        # query relevance (useful for session-start context injection).
        # In "full" mode, the relevance scoring already boosts static/pinned
        # items — no need to unconditionally pull every one.
        profile_ids: set[str] = set()
        if mode == "profile":
            for mem in self.store.ltm_list(
                status="active",
                limit=500,
                metadata_filter=metadata_filter,
            ):
                if mem.is_static or mem.pinned:
                    profile_ids.add(mem.memory_id)

        candidate_ids = union_ids | set(graph_scores) | profile_ids
        if memory_scope and mode != "profile":
            scoped_candidate_ids = candidate_ids & memory_scope
            target_count = max(1, int(top_k))
            if len(scoped_candidate_ids) < target_count:
                query_terms = self._extract_entities(query)
                for mem in self._memory_scope_rows(memory_scope):
                    if mem.memory_id in scoped_candidate_ids:
                        continue
                    if mem.status not in allowed_statuses:
                        continue
                    if not self._is_live(mem):
                        continue
                    score = self._scoped_lexical_score(
                        query_terms,
                        self._memory_content_terms(mem),
                    )
                    if score <= 0.0:
                        continue
                    fts_scores[mem.memory_id] = max(fts_scores.get(mem.memory_id, 0.0), score)
                    candidate_ids.add(mem.memory_id)

        memories: list[LongTermMemory] = []
        candidate_id_list = sorted(candidate_ids)
        if memory_scope:
            candidate_id_list = [
                memory_id for memory_id in candidate_id_list if memory_id in memory_scope
            ]
            scoped_by_id = {mem.memory_id: mem for mem in self._memory_scope_rows(memory_scope)}
            candidate_memories = [
                scoped_by_id[memory_id]
                for memory_id in candidate_id_list
                if memory_id in scoped_by_id
            ]
        else:
            candidate_memories = self.store.ltm_get_many(candidate_id_list)
        # Recall-manifest buckets — record *why* each considered candidate was
        # admitted or withheld, so the retrieval is auditable (see RecallManifest).
        manifest_excluded: list[RecallManifestEntry] = []
        manifest_retired: list[RecallManifestEntry] = []
        for mem in candidate_memories:
            if not self.policy.include_status(mem.status):
                manifest_excluded.append(
                    RecallManifestEntry(memory_id=mem.memory_id, reason=f"status:{mem.status}")
                )
                continue
            if not self._is_live(mem):
                reason = "forgotten" if mem.is_forgotten else "expired"
                manifest_retired.append(RecallManifestEntry(memory_id=mem.memory_id, reason=reason))
                continue
            if not self._matches_metadata_filter(mem, metadata_filter):
                manifest_excluded.append(
                    RecallManifestEntry(memory_id=mem.memory_id, reason="metadata_filter")
                )
                continue
            memories.append(mem)

        query_entities = self._extract_entities(query)
        words = query.strip().split()
        is_keyword_search = len(words) <= 3

        now = datetime.now(timezone.utc)
        scored: list[tuple[float, LongTermMemory, dict[str, float]]] = []
        for mem in memories:
            sem = semantic_scores.get(mem.memory_id, 0.0)
            fts = fts_scores.get(mem.memory_id, 0.0)
            graph = graph_scores.get(mem.memory_id, 0.0)
            recency = round(self._recency_score(mem, now=now), 6)

            # Apply a gradual exponential decay for very frequent accesses to prevent lock-in
            raw_acc = self._access_frequency_score(mem.access_count)
            time_since_access = 0.0
            if mem.last_accessed_at:
                parsed = _parse_iso(mem.last_accessed_at)
                if parsed:
                    time_since_access = max(0.0, (now - parsed).total_seconds() / 86400.0)
            access_decay = math.exp(-time_since_access / 30.0) if time_since_access > 0 else 1.0
            access_frequency = round(raw_acc * access_decay, 6)

            overlap = self._entity_overlap(query_entities, mem.entities)
            # Pinned / static memories get a slight boost to ensure they stay in context
            pinned_boost = 0.2 if mem.pinned else (0.1 if mem.is_static else 0.0)
            contradiction_penalty = self._contradiction_penalty(mem)
            contradiction_count = self._contradiction_count(mem)
            effective_confidence = effective_memory_confidence(mem, now=now)
            # Trust feedback: centred on the neutral prior so unrated memories
            # contribute exactly 0 (see _TRUST_WEIGHT).
            trust_score = mem.trust_score
            trust_adjustment = round(_TRUST_WEIGHT * (trust_score - 0.5), 6)
            # Situation match: centred on neutral 0.5 so a situation-free retrieval
            # or unsituated memory contributes 0 (see _SITUATION_WEIGHT).
            sit_match = situation_match(mem.situation_index, current_situation)
            situation_adjustment = round(_SITUATION_WEIGHT * (sit_match - 0.5), 6)
            # Domain-aware freshness: volatile-domain memories fade as they age
            # toward their TTL; non-volatile domains have no TTL → zero penalty.
            domain = mem.situation_index.get("domain") or mem.category
            domain_ttl = ttl_for_domain(domain)
            created = _parse_iso(mem.created_at)
            age_seconds = (now - created).total_seconds() if created else 0.0
            freshness = freshness_fraction(age_seconds, domain_ttl)
            freshness_penalty = round(_FRESHNESS_WEIGHT * freshness, 6)

            if is_keyword_search:
                w_sem, w_fts = 0.20, 0.42
            else:
                w_sem, w_fts = 0.40, 0.22

            score = round(
                (
                    sem * w_sem
                    + fts * w_fts
                    + graph * 0.18
                    + mem.importance * 0.15
                    + recency * 0.07
                    + access_frequency * 0.06
                    + overlap * 0.10
                    + effective_confidence * 0.05
                    + trust_adjustment
                    + situation_adjustment
                    + pinned_boost
                    - contradiction_penalty
                    - freshness_penalty
                ),
                6,
            )
            scored.append(
                (
                    score,
                    mem,
                    {
                        "semantic": sem,
                        "fts": fts,
                        "graph": graph,
                        "importance": mem.importance,
                        "recency": recency,
                        "access_count": float(mem.access_count),
                        "access_frequency": access_frequency,
                        "entity_overlap": overlap,
                        "pinned_boost": pinned_boost,
                        "contradiction_penalty": contradiction_penalty,
                        "contradiction_count": float(contradiction_count),
                        "effective_confidence": effective_confidence,
                        "trust_score": trust_score,
                        "trust_adjustment": trust_adjustment,
                        "situation_match": sit_match,
                        "situation_adjustment": situation_adjustment,
                        "domain_freshness": round(1.0 - freshness, 6),
                        "freshness_penalty": freshness_penalty,
                        "graph_reason": graph_reasons.get(mem.memory_id, ""),
                        "is_static": mem.is_static,
                        "final": score,
                    },
                )
            )

        scored.sort(key=lambda row: (-row[0], row[1].memory_id))

        # --- Separate static vs dynamic for tiered formatting ---
        static_lines: list[str] = []
        dynamic_lines: list[str] = []
        selected: list[LongTermMemory] = []
        debug_rows: list[dict[str, Any]] = []
        used_tokens = 0

        manifest_included: list[RecallManifestEntry] = []
        for row_score, mem, component in scored[: max(1, int(top_k) * 3)]:
            if len(selected) >= max(1, int(top_k)):
                # Considered and live, but the top-k slot is already full.
                manifest_excluded.append(
                    RecallManifestEntry(
                        memory_id=mem.memory_id, reason="below_top_k", score=row_score
                    )
                )
                continue
            suffix = " (pinned)" if mem.pinned else ""
            line = f"- [{mem.category}] {mem.content}{suffix}"
            line_tokens = _estimate_tokens(line)
            if used_tokens + line_tokens > self.token_budget:
                manifest_excluded.append(
                    RecallManifestEntry(
                        memory_id=mem.memory_id, reason="token_budget", score=row_score
                    )
                )
                continue
            if mem.is_static:
                static_lines.append(line)
            else:
                dynamic_lines.append(line)
            selected.append(mem)
            rationale = build_memory_use_rationale(
                mem,
                query=query,
                score_components=component,
                now=now,
                contradiction_count=int(component.get("contradiction_count", 0)),
            )
            debug_rows.append(
                {
                    "memory_id": mem.memory_id,
                    **component,
                    "why_used": rationale["why_used"],
                    "governance": rationale,
                }
            )
            manifest_included.append(
                RecallManifestEntry(
                    memory_id=mem.memory_id,
                    reason=rationale["why_used"] or "ranked",
                    score=row_score,
                )
            )
            used_tokens += line_tokens

        # Any scored candidate past the top-k*3 inspection window that we never
        # examined is also withheld for ranking reasons — record it as below_top_k.
        examined = {row[1].memory_id for row in scored[: max(1, int(top_k) * 3)]}
        for row_score, mem, _component in scored:
            if mem.memory_id in examined:
                continue
            manifest_excluded.append(
                RecallManifestEntry(memory_id=mem.memory_id, reason="below_top_k", score=row_score)
            )

        # --- Deduplication across static/dynamic/working ---
        working = self.store.wm_list(session_id)
        working_lines_raw = [f"- [working:{wm.memory_type}] {wm.content}" for wm in working[:6]]

        deduped_static, deduped_dynamic, deduped_working = self._deduplicate_by_priority(
            static_lines, dynamic_lines, working_lines_raw
        )

        lines: list[str] = []
        if deduped_static:
            lines.append("## Memory — core facts")
            lines.extend(deduped_static)
        if deduped_dynamic:
            lines.append("## Memory — recent context (may be stale — validate if needed)")
            lines.extend(deduped_dynamic)

        evidence_rows: list[SourceEvidenceSearchResult] = []
        evidence_items: list[SourceEvidenceUnit] = []
        if (
            mode != "profile"
            and self.source_evidence_retriever is not None
            and self.source_evidence_top_k > 0
        ):
            evidence_rows = self.source_evidence_retriever.search(
                query,
                top_k=self.source_evidence_top_k,
            )

        evidence_lines: list[str] = []
        for row in evidence_rows:
            evidence = self.store.source_evidence_get(row.evidence_id)
            if evidence is None:
                continue
            line = self._format_source_evidence_line(row)
            line_tokens = _estimate_tokens(line)
            if used_tokens + line_tokens > self.token_budget:
                continue
            if not evidence_lines:
                evidence_lines.append("## Source evidence — verbatim snippets")
            evidence_lines.append(line)
            evidence_items.append(evidence)
            used_tokens += line_tokens
        lines.extend(evidence_lines)

        working_items: list[WorkingMemoryItem] = []
        for wm, wm_line in zip(working[:6], working_lines_raw):
            if wm_line not in deduped_working:
                continue
            wm_tokens = _estimate_tokens(wm_line)
            if used_tokens + wm_tokens > self.token_budget:
                break
            lines.append(wm_line)
            working_items.append(wm)
            used_tokens += wm_tokens

        active_ids = [mem.memory_id for mem in selected if mem.status == "active"]
        self.store.ltm_touch_access(active_ids)

        context_items: list[LongTermMemory | WorkingMemoryItem | SourceEvidenceUnit] = []
        context_items.extend(selected)
        context_items.extend(evidence_items)
        context_items.extend(working_items)

        formatted = "\n".join(lines).strip()

        manifest = RecallManifest(
            run_id=str(session_id or ""),
            included=manifest_included,
            excluded=manifest_excluded,
            retired=manifest_retired,
        )
        # Recall-quality metrics from this recall's included components + manifest
        # counts (mean trust, stale-read / contradiction rate, situation fit).
        metrics = compute_recall_metrics(
            debug_rows,
            excluded_count=len(manifest_excluded),
            retired_count=len(manifest_retired),
        )

        result = MemoryContext(
            items=context_items,
            formatted_text=formatted,
            token_estimate=used_tokens,
            manifest=manifest,
            metrics=metrics,
            debug={
                "scored": debug_rows,
                "manifest": manifest.to_dict(),
                "metrics": metrics.to_dict(),
                "candidate_count": len(scored),
                "selected_count": len(selected),
                "source_evidence": [row.to_dict() for row in evidence_rows],
                "source_evidence_count": len(evidence_items),
                "working_count": len(working_items),
                "topk_semantic": self.topk_semantic,
                "topk_fts": self.topk_fts,
                "fetch_topk_semantic": semantic_fetch_k,
                "fetch_topk_fts": fts_fetch_k,
                "metadata_filter": dict(metadata_filter or {}),
                "memory_scope_count": len(memory_scope),
                "graph_expanded_count": len(graph_scores),
                "token_budget": self.token_budget,
                "mode": mode,
                "cache_hit": False,
            },
        )

        # --- Populate turn cache (store full result so items are preserved) ---
        if use_cache and formatted:
            self._turn_cache.set(cache_key, result)

        return result

    def invalidate_turn_cache(self, session_id: str) -> None:
        """Drop cached context for a session (call at the start of each new user turn)."""
        self._turn_cache.invalidate_session(session_id)

    def _memory_scope_rows(self, memory_scope: set[str]) -> list[LongTermMemory]:
        key = tuple(sorted(memory_scope))
        cached = self._scope_memory_cache.get(key)
        if cached is not None:
            return cached
        rows = self.store.ltm_get_many(key)
        if len(self._scope_memory_cache) >= 16:
            self._scope_memory_cache.pop(next(iter(self._scope_memory_cache)))
        self._scope_memory_cache[key] = rows
        return rows

    def _memory_content_terms(self, memory: LongTermMemory) -> set[str]:
        key = (memory.memory_id, memory.content_hash)
        cached = self._memory_terms_cache.get(key)
        if cached is not None:
            return cached
        terms = self._extract_entities(memory.content)
        if len(self._memory_terms_cache) >= 5000:
            self._memory_terms_cache.clear()
        self._memory_terms_cache[key] = terms
        return terms

    @staticmethod
    def _metadata_filter_cache_key(metadata_filter: dict[str, Any]) -> str:
        return ",".join(f"{key}={value!r}" for key, value in sorted(metadata_filter.items()))

    @staticmethod
    def _memory_scope_cache_digest(memory_scope: set[str]) -> str:
        payload = "\0".join(sorted(memory_scope)).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:12]

    @staticmethod
    def _scoped_fetch_k(
        configured_top_k: int,
        requested_top_k: int,
        metadata_filter: dict[str, Any] | None,
    ) -> int:
        if not metadata_filter:
            return max(1, int(configured_top_k))
        return max(1, int(configured_top_k), int(requested_top_k) * 3, 100)

    @staticmethod
    def _matches_metadata_filter(
        memory: LongTermMemory,
        metadata_filter: dict[str, Any] | None,
    ) -> bool:
        if not metadata_filter:
            return True
        metadata = dict(memory.metadata or {})
        for key, expected in metadata_filter.items():
            actual = metadata.get(str(key))
            if expected is None:
                if actual is not None:
                    return False
            elif str(actual) != str(expected):
                return False
        return True

    @staticmethod
    def _scoped_lexical_score(query_terms: set[str], content_terms: set[str]) -> float:
        if not query_terms:
            return 0.0
        if not content_terms:
            return 0.0
        overlap = query_terms & content_terms
        if not overlap:
            return 0.0
        return min(1.0, len(overlap) / max(1, len(query_terms)))
