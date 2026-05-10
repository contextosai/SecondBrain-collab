"""Hybrid source-evidence retrieval for memory context."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone

from brain.memory.models import SourceEvidenceSearchResult, SourceEvidenceUnit
from brain.memory.scoring import adaptive_lexical_score
from brain.memory.store import MemoryStore

from .retriever_common import _parse_iso
from .semantic_index import SourceEvidenceSemanticIndex


class SourceEvidenceRetriever:
    """Hybrid retriever for verbatim source evidence units."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        semantic_index: SourceEvidenceSemanticIndex | None = None,
        topk_semantic: int = 30,
        topk_fts: int = 30,
        neighbor_radius: int = 1,
    ):
        self.store = store
        self.semantic_index = semantic_index
        self.topk_semantic = topk_semantic
        self.topk_fts = topk_fts
        self.neighbor_radius = max(0, int(neighbor_radius))

    def search(
        self,
        query: str,
        *,
        top_k: int = 6,
        source_type: str | None = None,
        source_ref: str | None = None,
    ) -> list[SourceEvidenceSearchResult]:
        query = query.strip()
        if not query:
            return []

        components: dict[str, dict[str, float]] = {}
        reasons: dict[str, set[str]] = {}

        if self.semantic_index is not None:
            for candidate in self.semantic_index.search(
                query,
                top_k=self.topk_semantic,
                source_type=source_type,
                source_ref=source_ref,
            ):
                evidence = self.store.source_evidence_get(candidate.evidence_id)
                if evidence is None:
                    continue
                self._add_component(
                    components,
                    reasons,
                    evidence.evidence_id,
                    "semantic",
                    max(0.0, min(1.0, candidate.score)),
                    "semantic similarity",
                )

        for row in self.store.source_evidence_search_fts(
            query,
            top_k=self.topk_fts,
            source_type=source_type,
            source_ref=source_ref,
        ):
            self._add_component(
                components,
                reasons,
                row.evidence_id,
                "fts",
                max(0.0, min(1.0, row.score)),
                row.why_used or "keyword match",
            )

        for evidence in self.store.source_evidence_list(
            source_ref=source_ref,
            source_type=source_type,
            limit=5000,
        ):
            lexical = self._lexical_overlap_score(query, evidence.content)
            if lexical <= 0.0:
                continue
            self._add_component(
                components,
                reasons,
                evidence.evidence_id,
                "lexical",
                lexical,
                "lexical overlap",
            )

        words = query.split()
        is_keyword_search = len(words) <= 3
        scored: list[tuple[float, SourceEvidenceUnit, dict[str, float]]] = []
        for evidence_id, component in components.items():
            unit = self.store.source_evidence_get(evidence_id)
            if unit is None:
                continue
            sem = component.get("semantic", 0.0)
            fts = component.get("fts", 0.0)
            lexical = component.get("lexical", 0.0)
            recency = self._source_recency_score(unit)
            if is_keyword_search:
                w_sem, w_fts = 0.22, 0.44
            else:
                w_sem, w_fts = 0.42, 0.26
            score = round(
                sem * w_sem + fts * w_fts + lexical * 0.24 + recency * 0.04,
                6,
            )
            if score <= 0.0:
                continue
            scored.append((score, unit, component))

        scored.sort(key=lambda row: (-row[0], row[1].source_ref, row[1].chunk_index))
        results: list[SourceEvidenceSearchResult] = []
        used_ids: set[str] = set()
        for score, unit, component in scored:
            if unit.evidence_id in used_ids:
                continue
            expanded = self.store.source_evidence_neighbors(unit, radius=self.neighbor_radius)
            if not expanded:
                expanded = [unit]
            for neighbor in expanded:
                used_ids.add(neighbor.evidence_id)
            start = min(row.chunk_index for row in expanded)
            end = max(row.chunk_index for row in expanded)
            content = "\n".join(row.content for row in expanded)
            match_type = self._match_type(component)
            why = ", ".join(sorted(reasons.get(unit.evidence_id, {"retrieval match"})))
            if start != end and "neighbor context" not in why:
                why = f"{why}, neighbor context"
            results.append(
                SourceEvidenceSearchResult(
                    evidence_id=unit.evidence_id,
                    source_ref=unit.source_ref,
                    anchor=unit.anchor,
                    score=score,
                    match_type=match_type,
                    neighbor_span=(start, end),
                    why_used=why,
                    content=content,
                    source_type=unit.source_type,
                    chunk_index=unit.chunk_index,
                    entities=list(unit.entities),
                    metadata=dict(unit.metadata),
                )
            )
            if len(results) >= max(1, int(top_k)):
                break
        return results

    @staticmethod
    def _add_component(
        components: dict[str, dict[str, float]],
        reasons: dict[str, set[str]],
        evidence_id: str,
        key: str,
        score: float,
        reason: str,
    ) -> None:
        if score <= 0.0:
            return
        row = components.setdefault(evidence_id, {})
        row[key] = max(float(score), row.get(key, 0.0))
        reasons.setdefault(evidence_id, set()).add(reason)

    @staticmethod
    def _lexical_overlap_score(query: str, content: str) -> float:
        q_terms = set(re.findall(r"[a-zA-Z0-9_]{2,}", query.lower()))
        c_terms = set(re.findall(r"[a-zA-Z0-9_]{2,}", content.lower()))
        if not q_terms or not c_terms:
            return 0.0
        overlap = len(q_terms & c_terms)
        if overlap <= 0:
            return 0.0
        raw = overlap / max(1.0, math.sqrt(len(q_terms) * len(c_terms)))
        return max(0.0, min(1.0, adaptive_lexical_score(raw * 12.0, query)))

    @staticmethod
    def _source_recency_score(unit: SourceEvidenceUnit) -> float:
        parsed = _parse_iso(unit.source_created_at) or _parse_iso(unit.updated_at)
        if parsed is None:
            return 0.0
        age_days = max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds() / 86400.0)
        return max(0.0, 1.0 - (age_days / 365.0))

    @staticmethod
    def _match_type(component: dict[str, float]) -> str:
        active = [key for key in ("semantic", "fts", "lexical") if component.get(key, 0.0) > 0]
        if len(active) > 1:
            return "hybrid"
        return active[0] if active else "unknown"
