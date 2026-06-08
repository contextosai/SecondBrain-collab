"""Memory lifecycle operations: consolidation, synthesis, merge, and decay."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from brain.config import get_settings
from brain.eval.prompt_runtime import generate_with_prompt
from brain.memory.embeddings import cosine_similarity
from brain.memory.json_repair import parse_lenient_json_array
from brain.memory.models import (
    Episode,
    EpisodicEvent,
    LongTermMemory,
    MemoryLink,
    infer_situation_index,
)
from brain.memory.policy import MemoryPolicy
from brain.memory.store import MemoryStore, content_hash
from brain.prompts import PromptStore
from brain.providers.embedding_factory import build_embedding_backend

_PROMPT_STORE = PromptStore(allow_overrides=False)


@dataclass(frozen=True)
class SynthesisCandidate:
    category: str
    content: str
    confidence: float
    importance: float
    source_type: str
    source_episode_ids: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "content": self.content,
            "confidence": self.confidence,
            "importance": self.importance,
            "source_type": self.source_type,
            "source_episode_ids": list(self.source_episode_ids),
            "entities": list(self.entities),
        }


@dataclass(frozen=True)
class SynthesisReport:
    dry_run: bool
    lookback_days: int
    min_repeats: int
    proposed: list[SynthesisCandidate] = field(default_factory=list)
    created_ids: list[str] = field(default_factory=list)
    dedup_hits: int = 0
    links_added: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "lookback_days": self.lookback_days,
            "min_repeats": self.min_repeats,
            "proposed": [c.to_dict() for c in self.proposed],
            "created_ids": list(self.created_ids),
            "dedup_hits": self.dedup_hits,
            "links_added": self.links_added,
        }


@dataclass(frozen=True)
class DecayReport:
    dry_run: bool
    older_than_days: int
    decayed: list[dict[str, Any]] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "older_than_days": self.older_than_days,
            "decayed": list(self.decayed),
            "pruned": list(self.pruned),
        }


@dataclass(frozen=True)
class DedupMergeReport:
    dry_run: bool
    threshold: float
    evaluated_pairs: int = 0
    merges: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "threshold": self.threshold,
            "evaluated_pairs": self.evaluated_pairs,
            "merged_count": len(self.merges),
            "merges": list(self.merges),
        }


@dataclass(frozen=True)
class SituationBackfillReport:
    dry_run: bool
    enrich: bool
    scanned: int = 0
    skipped: int = 0
    updated: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "enrich": self.enrich,
            "scanned": self.scanned,
            "skipped": self.skipped,
            "updated_count": len(self.updated),
            "updated": list(self.updated),
        }


class MemoryConsolidator:
    """Deterministic maintenance operations over the memory ledger."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        policy: MemoryPolicy,
        dedup_sim_threshold: float = 0.92,
        ltm_budget: int = 10000,
        embedding_backend: Any | None = None,
        dedup_max_bucket_size: int = 400,
        dedup_max_neighbors: int = 80,
        llm_provider: Any | None = None,
        event_log: Any | None = None,
    ):
        self.store = store
        self.policy = policy
        self.dedup_sim_threshold = dedup_sim_threshold
        self.ltm_budget = ltm_budget
        self.dedup_max_bucket_size = max(20, int(dedup_max_bucket_size))
        self.dedup_max_neighbors = max(10, int(dedup_max_neighbors))
        self.llm_provider = llm_provider
        self.event_log = event_log if event_log is not None else getattr(store, "event_log", None)
        if embedding_backend is not None:
            self.embedding_backend = embedding_backend
        else:
            settings = get_settings()
            self.embedding_backend = build_embedding_backend(
                model_name=settings.retrieval.embedding_model,
                fallback_model_names=list(settings.retrieval.embedding_fallback_models),
                hash_dim=256,
            )

    def consolidate_session(self, session_id: str) -> Episode:
        episode = self.store.get_or_create_session_episode(session_id)
        wm_items = self.store.wm_list(session_id)

        goals = [item.content for item in wm_items if item.memory_type == "intent"]
        preferences = [item.content for item in wm_items if item.memory_type == "preference_signal"]
        entities = [item.content for item in wm_items if item.memory_type == "entity"]

        summary_parts: list[str] = []
        if goals:
            summary_parts.append(f"Goals: {'; '.join(goals[:3])}")
        if preferences:
            summary_parts.append(f"Preferences: {'; '.join(preferences[:3])}")
        if entities:
            summary_parts.append(f"Entities: {'; '.join(entities[:5])}")
        if not summary_parts:
            summary_parts.append("Session consolidated with no extracted working memory signals.")

        summary_text = " | ".join(summary_parts)
        self.store.ee_append(
            EpisodicEvent(
                event_id="",
                episode_id=episode.episode_id,
                ts="",
                seq_no=0,
                event_type="outcome",
                actor="system",
                summary=summary_text,
                detail={
                    "phase": "consolidation",
                    "session_id": session_id,
                    "working_memory_count": len(wm_items),
                    "working_memory": [item.to_dict() for item in wm_items],
                },
                entities=entities[:10],
                session_id=session_id,
                trace_id=episode.trace_id,
                created_at="",
            )
        )

        updated = self.store.ep_create(
            Episode(
                episode_id=episode.episode_id,
                episode_type=episode.episode_type,
                session_id=episode.session_id,
                trace_id=episode.trace_id,
                title=episode.title,
                summary=summary_text,
                started_at=episode.started_at,
                ended_at=datetime.now(timezone.utc).isoformat(),
                metadata=episode.metadata,
                created_at=episode.created_at,
            )
        )
        self.store.wm_clear_session(session_id)
        return updated

    def synthesize_long_term(
        self,
        *,
        lookback_days: int = 30,
        min_repeats: int = 3,
        dry_run: bool = False,
    ) -> SynthesisReport:
        since = (
            datetime.now(timezone.utc) - timedelta(days=max(1, int(lookback_days)))
        ).isoformat()
        episodes = self.store.ep_list(since=since, limit=5000)

        preference_bucket: dict[str, dict[str, Any]] = {}
        tool_bucket: dict[str, dict[str, Any]] = {}
        entity_bucket: dict[str, dict[str, Any]] = {}

        for episode in episodes:
            events = self.store.ee_list(episode.episode_id, limit=2000)
            for event in events:
                for entity in event.entities:
                    bucket = entity_bucket.setdefault(
                        entity,
                        {"count": 0, "episodes": set(), "details": set()},
                    )
                    bucket["count"] += 1
                    bucket["episodes"].add(episode.episode_id)
                    bucket["details"].add(entity)

                if event.event_type == "tool_use":
                    tool_name = str(event.detail.get("tool_name") or "")
                    if tool_name:
                        bucket = tool_bucket.setdefault(
                            tool_name,
                            {"count": 0, "episodes": set()},
                        )
                        bucket["count"] += 1
                        bucket["episodes"].add(episode.episode_id)

                working_rows = event.detail.get("working_memory")
                if isinstance(working_rows, list):
                    for row in working_rows:
                        if not isinstance(row, dict):
                            continue
                        if str(row.get("memory_type")) != "preference_signal":
                            continue
                        content = str(row.get("content") or "").strip()
                        if not content:
                            continue
                        confidence = float(row.get("confidence") or 0.5)
                        source_type = str(
                            row.get("metadata", {}).get("source_type") or "user_stated"
                        )
                        bucket = preference_bucket.setdefault(
                            content,
                            {"max_confidence": 0.0, "episodes": set(), "source_type": source_type},
                        )
                        bucket["max_confidence"] = max(bucket["max_confidence"], confidence)
                        bucket["episodes"].add(episode.episode_id)

        candidates: list[SynthesisCandidate] = []

        for content, details in preference_bucket.items():
            episode_count = len(details["episodes"])
            confidence = float(details["max_confidence"])
            if confidence >= 0.8 or episode_count >= 2:
                candidates.append(
                    SynthesisCandidate(
                        category="preference",
                        content=content,
                        confidence=confidence,
                        importance=min(0.95, 0.55 + (episode_count * 0.08)),
                        source_type=str(details["source_type"]),
                        source_episode_ids=sorted(details["episodes"]),
                    )
                )

        for tool_name, details in tool_bucket.items():
            if int(details["count"]) < max(1, int(min_repeats)):
                continue
            candidates.append(
                SynthesisCandidate(
                    category="habit",
                    content=f"Tool habit: frequently uses {tool_name}",
                    confidence=min(0.95, 0.5 + int(details["count"]) * 0.08),
                    importance=min(0.9, 0.45 + int(details["count"]) * 0.06),
                    source_type="system_derived",
                    source_episode_ids=sorted(details["episodes"]),
                    entities=[tool_name],
                )
            )

        for entity, details in entity_bucket.items():
            if len(details["episodes"]) < 3:
                continue
            candidates.append(
                SynthesisCandidate(
                    category="entity_knowledge",
                    content=f"Entity frequently appears in context: {entity}",
                    confidence=min(0.9, 0.45 + len(details["episodes"]) * 0.1),
                    importance=min(0.85, 0.4 + len(details["episodes"]) * 0.08),
                    source_type="system_derived",
                    source_episode_ids=sorted(details["episodes"]),
                    entities=[entity],
                )
            )

        llm_candidates = self._llm_synthesize_long_term(episodes=episodes, min_repeats=min_repeats)
        candidates.extend(llm_candidates)

        created_ids: list[str] = []
        dedup_hits = 0
        links_added = 0

        if not dry_run:
            for candidate in candidates:
                status = self.policy.new_memory_status(
                    candidate.category,
                    source_type=candidate.source_type,
                    confidence=candidate.confidence,
                )
                # Near-duplicate check (vector-style similarity) before insert.
                near_dup = self._find_near_duplicate(
                    content=candidate.content,
                    category=candidate.category,
                )
                if near_dup is not None:
                    dedup_hits += 1
                    links_added += self._add_synthesized_links(
                        memory_id=near_dup.memory_id,
                        source_episode_ids=candidate.source_episode_ids,
                        confidence=candidate.confidence,
                    )
                    continue

                proposed_id = f"ltm_{uuid4().hex}"
                created = self.store.ltm_add(
                    LongTermMemory(
                        memory_id=proposed_id,
                        status=status,
                        category=candidate.category,
                        content=candidate.content,
                        content_hash=content_hash(candidate.content),
                        importance=candidate.importance,
                        pinned=False,
                        source_type=candidate.source_type,
                        source_episode_ids=candidate.source_episode_ids,
                        entities=candidate.entities,
                        metadata={
                            "synthesized": True,
                            "confidence": candidate.confidence,
                            "method": "deterministic_heuristics",
                        },
                    ),
                    dedup=True,
                )
                target_memory_id = created.memory_id
                if created.memory_id != proposed_id:
                    dedup_hits += 1
                else:
                    created_ids.append(created.memory_id)
                links_added += self._add_synthesized_links(
                    memory_id=target_memory_id,
                    source_episode_ids=candidate.source_episode_ids,
                    confidence=candidate.confidence,
                )

        return SynthesisReport(
            dry_run=dry_run,
            lookback_days=lookback_days,
            min_repeats=min_repeats,
            proposed=candidates,
            created_ids=created_ids,
            dedup_hits=dedup_hits,
            links_added=links_added,
        )

    def ltm_merge(self, memory_a_id: str, memory_b_id: str) -> LongTermMemory:
        a = self.store.ltm_get(memory_a_id)
        b = self.store.ltm_get(memory_b_id)
        if a is None or b is None:
            missing = memory_a_id if a is None else memory_b_id
            raise ValueError(f"Long-term memory not found: {missing}")

        canonical, other = self._choose_canonical(a, b)
        merged_sources = sorted(set(canonical.source_episode_ids) | set(other.source_episode_ids))
        merged_entities = sorted(set(canonical.entities) | set(other.entities))
        merged_metadata = dict(canonical.metadata)
        merged_metadata["merged_from"] = sorted(
            set([other.memory_id] + list(canonical.metadata.get("merged_from", [])))
        )

        updated = self.store.ltm_edit(
            canonical.memory_id,
            source_episode_ids=merged_sources,
            entities=merged_entities,
            importance=max(canonical.importance, other.importance),
            metadata=merged_metadata,
        )
        self.store.link_add(
            MemoryLink(
                link_id="",
                from_id=canonical.memory_id,
                to_id=other.memory_id,
                link_type="supersedes",
                metadata={"merged_at": datetime.now(timezone.utc).isoformat()},
            )
        )
        self.store.ltm_deprecate(other.memory_id, reason=f"Superseded by {canonical.memory_id}")
        deprecated = self.store.ltm_get(other.memory_id)
        if deprecated is not None:
            self.store.ltm_audit_merge(
                canonical_before=canonical,
                other_before=other,
                canonical_after=updated,
                other_after=deprecated,
            )
        return updated

    def run_decay(self, *, older_than_days: int = 90, dry_run: bool = False) -> DecayReport:
        older = max(1, int(older_than_days))
        now = datetime.now(timezone.utc)

        memories = self.store.ltm_list(status=None, category=None, sort="recency", limit=50000)
        decayed: list[dict[str, Any]] = []
        pruned: list[str] = []

        for mem in memories:
            if mem.pinned:
                continue
            ts = self._timestamp_for_decay(mem)
            if ts is None:
                continue
            age_days = max(0.0, (now - ts).total_seconds() / 86400.0)
            if age_days <= older:
                continue
            decay_factor = min(0.35, (age_days - older) / 365.0)
            new_importance = max(0.0, mem.importance - decay_factor)
            if abs(new_importance - mem.importance) < 1e-6:
                continue
            decayed.append(
                {
                    "memory_id": mem.memory_id,
                    "old_importance": mem.importance,
                    "new_importance": round(new_importance, 4),
                    "age_days": round(age_days, 1),
                }
            )
            if not dry_run:
                self.store.ltm_edit(mem.memory_id, importance=new_importance)

        active = self.store.ltm_list(status="active", sort="importance", limit=50000)
        if len(active) > self.ltm_budget:
            overflow = len(active) - self.ltm_budget
            ranked = sorted(active, key=self._effective_score)
            for mem in ranked[:overflow]:
                pruned.append(mem.memory_id)
                if not dry_run:
                    self.store.ltm_deprecate(mem.memory_id, reason="Decay budget prune")

        return DecayReport(
            dry_run=dry_run,
            older_than_days=older,
            decayed=decayed,
            pruned=pruned,
        )

    def backfill_situation_index(
        self, *, dry_run: bool = False, enrich: bool = False
    ) -> SituationBackfillReport:
        """Populate missing situation_index on existing memories.

        Uses the same deterministic capture-time inference (domain = category,
        operating_window from content). Closes the gap for memories created before
        situation-aware memory existed. Idempotent and never overwrites an existing
        facet value:

        - default: only fills memories whose situation_index is empty.
        - ``enrich``: also merges newly-inferable facets into already-situated
          memories, keeping their existing facet values.
        """
        memories: list[LongTermMemory] = []
        for status in ("active", "pending"):
            memories.extend(self.store.ltm_list(status=status, limit=1_000_000))

        scanned = 0
        skipped = 0
        updated: list[dict[str, Any]] = []
        for mem in memories:
            scanned += 1
            proposed = infer_situation_index(
                category=mem.category, entities=mem.entities, content=mem.content
            )
            current = dict(mem.situation_index)
            if current and not enrich:
                skipped += 1
                continue
            # Merge proposed under current so existing facet values always win.
            merged = {**proposed, **current}
            if merged == current:
                skipped += 1
                continue
            updated.append({"memory_id": mem.memory_id, "situation_index": merged})
            if not dry_run:
                self.store.ltm_edit(
                    mem.memory_id, _action="backfill_situation", situation_index=merged
                )

        return SituationBackfillReport(
            dry_run=dry_run, enrich=enrich, scanned=scanned, skipped=skipped, updated=updated
        )

    def dedup_merge_similar(self, *, dry_run: bool = False) -> DedupMergeReport:
        candidates: list[LongTermMemory] = []
        candidates.extend(self.store.ltm_list(status="active", sort="updated", limit=50000))
        candidates.extend(self.store.ltm_list(status="pending", sort="updated", limit=50000))

        by_id: dict[str, LongTermMemory] = {mem.memory_id: mem for mem in candidates}
        groups: dict[str, list[str]] = {}
        for mem in candidates:
            groups.setdefault(mem.category, []).append(mem.memory_id)

        evaluated_pairs = 0
        merges: list[dict[str, Any]] = []
        deprecated_ids: set[str] = set()

        for category in sorted(groups):
            ids = sorted(set(groups[category]))
            if len(ids) < 2:
                continue

            index_map = {memory_id: idx for idx, memory_id in enumerate(ids)}
            category_rows = [by_id[memory_id] for memory_id in ids if memory_id in by_id]
            vectors = self.embedding_backend.encode([row.content for row in category_rows])
            embeddings = {
                row.memory_id: vectors[idx]
                for idx, row in enumerate(category_rows)
                if idx < len(vectors)
            }
            block_keys_by_id = {
                memory_id: self._dedup_block_keys(by_id[memory_id].content)
                for memory_id in ids
                if memory_id in by_id
            }
            block_index: dict[str, list[str]] = {}
            for memory_id, keys in block_keys_by_id.items():
                for key in keys:
                    block_index.setdefault(key, []).append(memory_id)

            for idx, memory_a_id in enumerate(ids):
                if memory_a_id in deprecated_ids:
                    continue
                memory_a = by_id.get(memory_a_id) or self.store.ltm_get(memory_a_id)
                if memory_a is None or memory_a.status == "deprecated":
                    continue

                candidate_neighbors = self._dedup_candidate_neighbors(
                    memory_a_id=memory_a_id,
                    current_idx=idx,
                    block_keys_by_id=block_keys_by_id,
                    block_index=block_index,
                    index_map=index_map,
                )
                for memory_b_id in candidate_neighbors:
                    if memory_b_id in deprecated_ids:
                        continue
                    memory_b = by_id.get(memory_b_id) or self.store.ltm_get(memory_b_id)
                    if memory_b is None or memory_b.status == "deprecated":
                        continue

                    left_vec = embeddings.get(memory_a.memory_id)
                    right_vec = embeddings.get(memory_b.memory_id)
                    if left_vec is None or right_vec is None:
                        similarity = self._semantic_similarity(memory_a.content, memory_b.content)
                    else:
                        similarity = cosine_similarity(left_vec, right_vec)
                    evaluated_pairs += 1
                    if similarity < self.dedup_sim_threshold:
                        continue

                    if self._is_contradiction(memory_a.content, memory_b.content):
                        canonical_preview, other_preview = self._choose_canonical(
                            memory_a, memory_b
                        )
                        if dry_run:
                            merges.append(
                                {
                                    "category": category,
                                    "canonical_id": canonical_preview.memory_id,
                                    "deprecated_id": other_preview.memory_id,
                                    "similarity": round(similarity, 4),
                                    "contradiction": True,
                                }
                            )
                            deprecated_ids.add(other_preview.memory_id)
                            if other_preview.memory_id == memory_a.memory_id:
                                memory_a = canonical_preview
                                break
                            continue

                        self.store.ltm_deprecate(
                            other_preview.memory_id,
                            reason=f"Contradicted by {canonical_preview.memory_id}",
                        )
                        self.store.link_add(
                            MemoryLink(
                                link_id="",
                                from_id=canonical_preview.memory_id,
                                to_id=other_preview.memory_id,
                                link_type="contradicts",
                                metadata={"detected_at": datetime.now(timezone.utc).isoformat()},
                            )
                        )
                        merges.append(
                            {
                                "category": category,
                                "canonical_id": canonical_preview.memory_id,
                                "deprecated_id": other_preview.memory_id,
                                "similarity": round(similarity, 4),
                                "contradiction": True,
                            }
                        )
                        deprecated_ids.add(other_preview.memory_id)
                        by_id.pop(other_preview.memory_id, None)
                        if other_preview.memory_id == memory_a_id:
                            break
                        continue

                    if dry_run:
                        canonical_preview, other_preview = self._choose_canonical(
                            memory_a, memory_b
                        )
                        merges.append(
                            {
                                "category": category,
                                "canonical_id": canonical_preview.memory_id,
                                "deprecated_id": other_preview.memory_id,
                                "similarity": round(similarity, 4),
                            }
                        )
                        deprecated_ids.add(other_preview.memory_id)
                        if other_preview.memory_id == memory_a.memory_id:
                            memory_a = canonical_preview
                            break
                        continue

                    merged = self.ltm_merge(memory_a.memory_id, memory_b.memory_id)
                    canonical_id = merged.memory_id
                    deprecated_id = (
                        memory_b.memory_id
                        if canonical_id == memory_a.memory_id
                        else memory_a.memory_id
                    )
                    merges.append(
                        {
                            "category": category,
                            "canonical_id": canonical_id,
                            "deprecated_id": deprecated_id,
                            "similarity": round(similarity, 4),
                        }
                    )
                    deprecated_ids.add(deprecated_id)
                    by_id[canonical_id] = merged
                    by_id.pop(deprecated_id, None)
                    if canonical_id not in embeddings:
                        encoded = self.embedding_backend.encode([merged.content])
                        if encoded:
                            embeddings[canonical_id] = encoded[0]
                    memory_a = merged
                    if deprecated_id == memory_a_id:
                        break

        return DedupMergeReport(
            dry_run=dry_run,
            threshold=self.dedup_sim_threshold,
            evaluated_pairs=evaluated_pairs,
            merges=merges,
        )

    def _choose_canonical(
        self, a: LongTermMemory, b: LongTermMemory
    ) -> tuple[LongTermMemory, LongTermMemory]:
        def rank(mem: LongTermMemory) -> tuple[int, float, int, str]:
            return (
                1 if mem.pinned else 0,
                float(mem.importance),
                1 if mem.status == "active" else 0,
                mem.updated_at or "",
            )

        if rank(a) >= rank(b):
            return a, b
        return b, a

    def _llm_synthesize_long_term(
        self,
        *,
        episodes: list[Episode],
        min_repeats: int = 3,
    ) -> list[SynthesisCandidate]:
        if self.llm_provider is None:
            return []

        summaries: list[str] = []
        for ep in episodes:
            if ep.summary:
                summaries.append(f"[{ep.title or ep.episode_id}] {ep.summary}")

        if not summaries:
            return []
        session_summaries = "\n".join(summaries[:50])

        try:
            runtime = generate_with_prompt(
                self.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="memory.consolidate.long_term",
                variables={"session_summaries": session_summaries},
                tools=[],
                tool_choice="none",
                request_text="Synthesize recurring long-term memories from recent session summaries.",  # noqa: E501
                context_text=session_summaries,
                callsite="memory.consolidator.synthesize_long_term",
                event_log=self.event_log,
            )
            raw = (runtime.result.text or "").strip()
            parsed = parse_lenient_json_array(raw) or []
        except Exception:
            return []

        candidates: list[SynthesisCandidate] = []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content", "")).strip()
            if not content:
                continue
            cat = str(item.get("category", "entity_knowledge"))
            if cat not in ("preference", "habit", "entity_knowledge"):
                cat = "entity_knowledge"

            candidates.append(
                SynthesisCandidate(
                    category=cat,
                    content=content,
                    confidence=max(0.0, min(1.0, float(item.get("confidence", 0.5)))),
                    importance=max(0.0, min(1.0, float(item.get("importance", 0.5)))),
                    source_type="system_derived",
                    source_episode_ids=[],
                    entities=[str(e) for e in item.get("entities", []) if e],
                )
            )
        return candidates

    def _is_contradiction(self, a_content: str, b_content: str) -> bool:
        if self.llm_provider is None:
            return False
        try:
            runtime = generate_with_prompt(
                self.llm_provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="memory.consolidate.contradiction",
                variables={"memory_a": a_content, "memory_b": b_content},
                tools=[],
                tool_choice="none",
                request_text=f"Check whether these memories contradict: {a_content} || {b_content}",
                context_text=f"Memory A: {a_content}\nMemory B: {b_content}",
                callsite="memory.consolidator.contradiction",
                event_log=self.event_log,
            )
            text = (runtime.result.text or "").strip().lower()
            return "yes" in text[:10]
        except Exception:
            return False

    def _timestamp_for_decay(self, mem: LongTermMemory) -> datetime | None:
        for value in (mem.last_accessed_at, mem.updated_at, mem.created_at):
            if not value:
                continue
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
        return None

    def _effective_score(self, mem: LongTermMemory) -> float:
        now = datetime.now(timezone.utc)
        ts = self._timestamp_for_decay(mem)
        recent_boost = 0.0
        if ts is not None:
            age_days = max(0.0, (now - ts).total_seconds() / 86400.0)
            recent_boost = max(0.0, 0.2 - (age_days / 365.0))
        pinned_boost = 0.5 if mem.pinned else 0.0
        return float(mem.importance) + pinned_boost + recent_boost

    def _add_synthesized_links(
        self,
        *,
        memory_id: str,
        source_episode_ids: list[str],
        confidence: float,
    ) -> int:
        added = 0
        for episode_id in source_episode_ids:
            self.store.link_add(
                MemoryLink(
                    link_id="",
                    from_id=memory_id,
                    to_id=episode_id,
                    link_type="synthesized_from",
                    metadata={"confidence": confidence},
                )
            )
            added += 1
        return added

    def _find_near_duplicate(self, *, content: str, category: str) -> LongTermMemory | None:
        candidates: list[LongTermMemory] = []
        candidates.extend(
            self.store.ltm_list(category=category, status="active", sort="updated", limit=50000)
        )
        candidates.extend(
            self.store.ltm_list(category=category, status="pending", sort="updated", limit=50000)
        )
        if not candidates:
            return None

        vectors = self.embedding_backend.encode(
            [content] + [candidate.content for candidate in candidates]
        )
        query_vec = vectors[0] if vectors else []

        best: LongTermMemory | None = None
        best_score = -1.0
        for idx, candidate in enumerate(candidates, start=1):
            candidate_vec = vectors[idx] if idx < len(vectors) else []
            if query_vec and candidate_vec:
                score = max(
                    cosine_similarity(query_vec, candidate_vec),
                    self._lexical_similarity(content, candidate.content),
                )
            else:
                score = self._semantic_similarity(content, candidate.content)
            if score < self.dedup_sim_threshold:
                continue
            if (
                best is None
                or score > best_score
                or (abs(score - best_score) < 1e-9 and candidate.memory_id < best.memory_id)
            ):
                best = candidate
                best_score = score
        return best

    def _semantic_similarity(self, left: str, right: str) -> float:
        vectors = self.embedding_backend.encode([left, right])
        if len(vectors) < 2:
            return 0.0
        left_vec, right_vec = vectors[0], vectors[1]
        return max(cosine_similarity(left_vec, right_vec), self._lexical_similarity(left, right))

    def _lexical_similarity(self, left: str, right: str) -> float:
        left_tokens = self._similarity_tokens(left)
        right_tokens = self._similarity_tokens(right)
        if not left_tokens or not right_tokens:
            return 0.0

        left_set = set(left_tokens)
        right_set = set(right_tokens)
        overlap = len(left_set & right_set)
        union = len(left_set | right_set)
        if union == 0:
            return 0.0

        jaccard = overlap / union
        coverage = overlap / min(len(left_set), len(right_set))
        return max(jaccard, coverage * 0.92)

    def _similarity_tokens(self, text: str) -> list[str]:
        stopwords = {"the", "and", "for", "with", "from", "into"}
        return [
            self._similarity_stem(token)
            for token in re.findall(r"[a-z0-9_]{2,}", text.lower())
            if token not in stopwords
        ]

    @staticmethod
    def _similarity_stem(token: str) -> str:
        for suffix in ("ments", "ment", "ations", "ation", "ions", "ing", "ed", "es", "s"):
            if token.endswith(suffix) and len(token) > len(suffix) + 3:
                return token[: -len(suffix)]
        return token

    def _dedup_candidate_neighbors(
        self,
        *,
        memory_a_id: str,
        current_idx: int,
        block_keys_by_id: dict[str, tuple[str, ...]],
        block_index: dict[str, list[str]],
        index_map: dict[str, int],
    ) -> list[str]:
        category_size = max(1, len(index_map))
        broad_bucket_limit = min(
            self.dedup_max_bucket_size,
            max(20, int(category_size * 0.25)),
        )
        scores: dict[str, float] = {}
        shared_keys: dict[str, int] = {}
        keys = sorted(
            block_keys_by_id.get(memory_a_id, ()),
            key=lambda key: (len(block_index.get(key, ())), key),
        )
        for key in keys:
            bucket = block_index.get(key, [])
            if len(bucket) > broad_bucket_limit:
                continue
            weight = 1.0 / max(1, len(bucket))
            for candidate_id in bucket:
                idx = index_map.get(candidate_id, -1)
                if idx <= current_idx:
                    continue
                scores[candidate_id] = scores.get(candidate_id, 0.0) + weight
                shared_keys[candidate_id] = shared_keys.get(candidate_id, 0) + 1
        ranked = sorted(
            scores,
            key=lambda memory_id: (
                -shared_keys.get(memory_id, 0),
                -scores.get(memory_id, 0.0),
                index_map.get(memory_id, 10**9),
            ),
        )
        return ranked[: self.dedup_max_neighbors]

    def _dedup_block_keys(self, text: str) -> tuple[str, ...]:
        stopwords = {
            "the",
            "and",
            "with",
            "that",
            "this",
            "from",
            "into",
            "for",
            "user",
            "uses",
            "using",
            "use",
            "prefer",
            "prefers",
        }
        tokens = [
            token for token in re.findall(r"[a-z0-9_]{3,}", text.lower()) if token not in stopwords
        ]
        unique_tokens: list[str] = []
        seen: set[str] = set()
        for token in tokens:
            if token in seen:
                continue
            seen.add(token)
            unique_tokens.append(token)

        keys: set[str] = set()
        for token in unique_tokens[:6]:
            if len(token) >= 4:
                keys.add(f"tok:{token}")
        if unique_tokens:
            keys.add(f"prefix:{' '.join(unique_tokens[:3])[:36]}")
        if not keys:
            normalized = " ".join(text.lower().split())
            keys.add(f"raw:{normalized[:36]}")
        return tuple(sorted(keys))
