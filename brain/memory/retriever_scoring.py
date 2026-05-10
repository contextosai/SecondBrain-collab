"""Scoring helpers mixed into the public memory retriever."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone

from brain.memory.models import LongTermMemory, SourceEvidenceSearchResult

from .retriever_common import (
    _DEFAULT_GRAPH_LINK_WEIGHT,
    _GRAPH_EXPANSION_SKIP_LINK_TYPES,
    _GRAPH_LINK_WEIGHTS,
    _parse_iso,
)


class MemoryRetrieverScoringMixin:
    def _expanded_queries(self, query: str) -> list[str]:
        """Return the variants list to embed; always at least ``[query]``."""
        q = (query or "").strip()
        if not q or not self._query_expansion_enabled:
            return [q] if q else []
        if len(q.split()) <= 4:
            return [q]
        from brain.retrieve.query_expansion import expand_query

        return expand_query(
            q,
            n_variants=self._query_expansion_max_variants,
            llm_provider=self._query_expansion_llm,
        )

    @staticmethod
    def _adaptive_k(query: str, base_k: int) -> int:
        """Scale top_k to query intent."""
        words = (query or "").strip().split()
        if not words:
            return base_k
        lowered = " ".join(words).lower()
        synth = (
            "compare" in lowered
            or "summarize" in lowered
            or "summarise" in lowered
            or "between" in lowered
            or lowered.startswith(("why ", "how "))
            or " explain " in f" {lowered} "
        )
        if synth:
            return max(base_k, 20)
        if len(words) <= 8 and not synth:
            return min(base_k, 5)
        return base_k

    @staticmethod
    def _is_live(mem: LongTermMemory) -> bool:
        """Return True if a memory should appear in retrieval results."""
        if mem.is_forgotten:
            return False
        if mem.forget_after:
            try:
                expiry = datetime.fromisoformat(mem.forget_after.replace("Z", "+00:00"))
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                else:
                    expiry = expiry.astimezone(timezone.utc)
                if datetime.now(timezone.utc) >= expiry:
                    return False
            except ValueError:
                pass
        return True

    @staticmethod
    def _deduplicate_by_priority(
        static: list[str],
        dynamic: list[str],
        search: list[str],
    ) -> tuple[list[str], list[str], list[str]]:
        """Remove duplicates across tiers, favoring higher-priority tiers."""
        seen: set[str] = set()
        out_static: list[str] = []
        out_dynamic: list[str] = []
        out_search: list[str] = []

        for text in static:
            t = text.strip()
            if t and t not in seen:
                seen.add(t)
                out_static.append(t)

        for text in dynamic:
            t = text.strip()
            if t and t not in seen:
                seen.add(t)
                out_dynamic.append(t)

        for text in search:
            t = text.strip()
            if t and t not in seen:
                seen.add(t)
                out_search.append(t)

        return out_static, out_dynamic, out_search

    def _allowed_statuses(self) -> list[str]:
        statuses = ["active"]
        if self.policy.settings.include_pending_in_context:
            statuses.append("pending")
        return statuses

    @staticmethod
    def _format_source_evidence_line(row: SourceEvidenceSearchResult) -> str:
        snippet = " ".join(row.content.strip().split())
        if len(snippet) > 700:
            snippet = snippet[:697].rstrip() + "..."
        anchor = row.anchor or row.source_ref
        span = ""
        if row.neighbor_span and row.neighbor_span[0] != row.neighbor_span[1]:
            span = f"; chunks {row.neighbor_span[0]}-{row.neighbor_span[1]}"
        return (
            f"- [source_evidence:{row.source_type}] {snippet} "
            f"(source: {anchor}; id: {row.evidence_id}; match: {row.match_type}{span})"
        )

    def _linked_candidate_scores(
        self,
        seed_scores: dict[str, float],
        allowed_statuses: list[str],
    ) -> tuple[dict[str, float], dict[str, str]]:
        """Return one-hop memory-link neighbors for retrieved memories.

        Semantic and FTS hits are still the anchors. This adds graph recall for
        bridge facts that may not share enough query terms to rank directly.
        Uses two IN-clause queries instead of 2N individual queries.
        """
        active_seeds = {mid: s for mid, s in seed_scores.items() if s > 0}
        if not active_seeds:
            return {}, {}

        links = self.store.link_list_for_seeds(
            list(active_seeds),
            skip_link_types=_GRAPH_EXPANSION_SKIP_LINK_TYPES,
        )

        allowed = set(allowed_statuses)
        graph_scores: dict[str, float] = {}
        graph_reasons: dict[str, str] = {}
        for link in links:
            if link.from_id in active_seeds and link.to_id not in seed_scores:
                seed_id, neighbor_id, direction = link.from_id, link.to_id, "from"
            elif link.to_id in active_seeds and link.from_id not in seed_scores:
                seed_id, neighbor_id, direction = link.to_id, link.from_id, "to"
            else:
                continue

            mem = self.store.ltm_get(neighbor_id)
            if mem is None or not self._is_live(mem):
                continue
            if mem.status not in allowed:
                continue

            weight = _GRAPH_LINK_WEIGHTS.get(link.link_type, _DEFAULT_GRAPH_LINK_WEIGHT)
            score = round(max(0.0, min(1.0, active_seeds[seed_id] * weight)), 6)
            if score <= graph_scores.get(neighbor_id, 0.0):
                continue
            graph_scores[neighbor_id] = score
            graph_reasons[neighbor_id] = f"linked memory via {link.link_type} {direction} {seed_id}"

        return graph_scores, graph_reasons

    def _recency_score(self, mem: LongTermMemory, *, now: datetime | None = None) -> float:
        candidates = [
            _parse_iso(mem.last_accessed_at),
            _parse_iso(mem.updated_at),
            _parse_iso(mem.created_at),
        ]
        valid = [ts for ts in candidates if ts is not None]
        if not valid:
            return 0.0
        ts = max(valid)
        current = now or datetime.now(timezone.utc)
        age_days = max(0.0, (current - ts).total_seconds() / 86400.0)
        return max(0.0, 1.0 - (age_days / 180.0))

    def _access_frequency_score(self, access_count: int) -> float:
        value = max(0, int(access_count))
        # Log-normalized score that saturates near 1.0 around ~100 accesses.
        return min(1.0, math.log1p(value) / math.log(101.0))

    def _extract_entities(self, text: str) -> set[str]:
        entities = set()
        for match in re.findall(r"\b[A-Z][a-zA-Z0-9_]+(?:\s+[A-Z][a-zA-Z0-9_]+)*\b", text):
            entities.add(match.lower())
        for token in re.findall(r"\b[a-zA-Z][a-zA-Z0-9_-]{2,}\b", text.lower()):
            if token in {"the", "and", "with", "that", "this", "from", "into", "for"}:
                continue
            entities.add(token)
        return entities

    def _entity_overlap(self, query_entities: set[str], memory_entities: list[str]) -> float:
        if not query_entities or not memory_entities:
            return 0.0
        mem_set = {value.lower() for value in memory_entities}
        overlap = query_entities & mem_set
        if not overlap:
            return 0.0
        return min(1.0, len(overlap) / max(1, len(mem_set)))

    def _contradiction_penalty(self, mem: LongTermMemory) -> float:
        # Penalize memories that are contradicted by newer/preferred rows.
        incoming = self.store.link_list(to_id=mem.memory_id, link_type="contradicts")
        if not incoming:
            return 0.0
        return min(0.35, 0.15 + (len(incoming) - 1) * 0.05)

    def _contradiction_count(self, mem: LongTermMemory) -> int:
        return len(self.store.link_list(to_id=mem.memory_id, link_type="contradicts"))
