"""Compound Memory Synthesis — creates emergent knowledge from Chitta clusters.

Scans Chitta memories, clusters related facts by keyword overlap, then
uses LLM (or deterministic fallback) to synthesize higher-order insights
from each cluster.  The resulting synthesis memories are stored back into
Chitta as ``semantic`` entries with boosted importance.

This is the superhuman capability: holding *thousands* of facts in mind
simultaneously and deriving second-order knowledge that no single memory
contained — a task that overwhelms human working memory limits.

Usage:
    synth = CompoundMemorySynthesizer(config)
    new_ids = synth.synthesize(chitta_store, llm_provider=provider)
"""

from __future__ import annotations

import logging
import re
from typing import Any

from brain.antahkarana.chitta.models import ChittaMemory
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.utils.text_clustering import (
    cluster as _tc_cluster,
)
from brain.antahkarana.utils.text_clustering import (
    keywords as _keyword_set,
)

log = logging.getLogger(__name__)

_CLUSTER_MIN_SIZE: int = 3  # minimum memories per cluster
_CLUSTER_MAX_MEMBERS: int = 8  # max memories to send to LLM per cluster
_SYNTHESIS_IMPORTANCE: float = 0.85  # importance assigned to synthesised memories


class CompoundMemorySynthesizer:
    """Clusters Chitta memories and synthesizes higher-order semantic insights.

    Two modes:
    - **LLM mode** (when llm_provider given): sends cluster to LLM prompt
    - **Deterministic fallback**: builds a bullet-point summary of the cluster
    """

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        similarity_threshold: float = 0.20,
        min_cluster_size: int = _CLUSTER_MIN_SIZE,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._sim_threshold = similarity_threshold
        self._min_cluster_size = min_cluster_size

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def synthesize(
        self,
        chitta_store: Any,
        *,
        llm_provider: Any | None = None,
        store_types: list[str] | None = None,
        min_importance: float = 0.3,
        top_k: int = 100,
    ) -> list[str]:
        """Cluster memories and store synthesis insights.

        Parameters
        ----------
        chitta_store:
            ChittaStore instance to read from and write to.
        llm_provider:
            Optional LLM provider for richer synthesis.
        store_types:
            Which memory types to include (default: semantic + episodic).
        min_importance:
            Only synthesize memories above this threshold.
        top_k:
            Max memories to pull for clustering.

        Returns
        -------
        list[str]
            IDs of newly created synthesis memories.
        """
        types = store_types or ["semantic", "episodic"]
        memories: list[ChittaMemory] = []
        for stype in types:
            try:
                batch = chitta_store.recall(
                    query="", top_k=top_k // len(types), store_types=[stype]
                )
                memories.extend(m for m in batch if m.importance >= min_importance)
            except Exception:
                pass

        if len(memories) < self._min_cluster_size:
            log.debug("synthesis: not enough memories (%d) to cluster", len(memories))
            return []

        clusters = self._cluster(memories)
        log.info(
            "synthesis: %d memories → %d clusters (threshold=%.2f)",
            len(memories),
            len(clusters),
            self._sim_threshold,
        )

        new_ids: list[str] = []
        for cluster in clusters:
            if len(cluster) < self._min_cluster_size:
                continue
            memory_id = self._synthesize_cluster(cluster, chitta_store, llm_provider=llm_provider)
            if memory_id:
                new_ids.append(memory_id)

        if new_ids:
            log.info("synthesis: created %d compound memory entries", len(new_ids))
            # Surface to Prometheus so QUALITY.md can attribute uplift to
            # the Chitta layer. Best-effort — never block synthesis on
            # observability.
            try:
                from brain.serve.metrics import record_chitta_synthesis

                record_chitta_synthesis(len(new_ids), category="compound")
            except Exception:  # noqa: BLE001
                pass
        return new_ids

    def synthesize_dry(
        self,
        chitta_store: Any,
        *,
        llm_provider: Any | None = None,
        store_types: list[str] | None = None,
        min_importance: float = 0.3,
        top_k: int = 100,
        recency_window_days: int | None = None,
    ) -> tuple[list[str], list[list[ChittaMemory]]]:
        """Cluster + synthesise without persisting back to the chitta store.

        Returns ``(insights, clusters)`` so callers (e.g. the daily brief)
        can present the synthesised text alongside the underlying memory
        clusters. Filters memories to the last ``recency_window_days`` when
        provided so briefs surface fresh patterns.
        """
        types = store_types or ["semantic", "episodic"]
        memories: list[ChittaMemory] = []
        for stype in types:
            try:
                batch = chitta_store.recall(
                    query="", top_k=top_k // len(types), store_types=[stype]
                )
                memories.extend(m for m in batch if m.importance >= min_importance)
            except Exception:
                pass

        if recency_window_days is not None:
            from datetime import datetime, timedelta, timezone

            cutoff = datetime.now(timezone.utc) - timedelta(days=recency_window_days)
            memories = [m for m in memories if m.created_at >= cutoff]

        if len(memories) < self._min_cluster_size:
            return [], []

        clusters = self._cluster(memories)
        insights: list[str] = []
        kept_clusters: list[list[ChittaMemory]] = []
        for cluster in clusters:
            if len(cluster) < self._min_cluster_size:
                continue
            members = cluster[:_CLUSTER_MAX_MEMBERS]
            text = self._compose_synthesis(members, llm_provider=llm_provider)
            if not text.strip():
                continue
            insights.append(text)
            kept_clusters.append(cluster)
        return insights, kept_clusters

    # ------------------------------------------------------------------
    # Clustering
    # ------------------------------------------------------------------

    def _cluster(self, memories: list[ChittaMemory]) -> list[list[ChittaMemory]]:
        """Greedy single-linkage clustering — delegates to shared utility."""
        return _tc_cluster(
            memories,
            key=lambda m: m.content,
            threshold=self._sim_threshold,
        )

    # ------------------------------------------------------------------
    # Synthesis
    # ------------------------------------------------------------------

    def _synthesize_cluster(
        self,
        cluster: list[ChittaMemory],
        chitta_store: Any,
        *,
        llm_provider: Any | None = None,
    ) -> str | None:
        """Synthesize one cluster and store the result."""
        members = cluster[:_CLUSTER_MAX_MEMBERS]
        synthesis_text = self._compose_synthesis(members, llm_provider=llm_provider)
        if not synthesis_text.strip():
            return None

        # Derive metadata
        source_ids = [m.id for m in members]
        avg_importance = sum(m.importance for m in members) / len(members)
        boosted_importance = min(1.0, avg_importance * 1.3 + 0.1)  # compound boost

        memory_id = chitta_store.store(
            content=synthesis_text,
            store_type="semantic",
            importance=min(1.0, max(boosted_importance, _SYNTHESIS_IMPORTANCE)),
            metadata={
                "synthesis": True,
                "source_ids": source_ids,
                "cluster_size": len(cluster),
                "method": "compound_synthesis",
            },
        )
        log.debug(
            "synthesis: cluster[%d] → memory %s (importance=%.3f)",
            len(cluster),
            memory_id,
            boosted_importance,
        )
        return memory_id

    def _compose_synthesis(
        self,
        members: list[ChittaMemory],
        *,
        llm_provider: Any | None = None,
    ) -> str:
        """Build synthesis text from cluster members."""
        if llm_provider is not None:
            try:
                return self._llm_synthesis(members, llm_provider)
            except Exception as exc:
                log.debug("LLM synthesis failed, using fallback: %s", exc)

        return self._deterministic_synthesis(members)

    def _llm_synthesis(
        self,
        members: list[ChittaMemory],
        llm_provider: Any,
    ) -> str:
        """Call LLM to synthesize a higher-order insight from the cluster."""
        import json

        from brain.antahkarana.prompting import complete_json_prompt

        invocation = complete_json_prompt(
            "antahkarana.chitta.synthesis",
            variables={
                "memories_json": json.dumps(
                    [
                        {
                            "type": m.store_type,
                            "content": m.content[:300],
                            "importance": round(m.importance, 3),
                        }
                        for m in members
                    ],
                    default=str,
                ),
                "cluster_size": str(len(members)),
            },
            ctx={"llm_provider": llm_provider},
        )

        response = invocation.response or {}
        synthesis = str(response.get("synthesis") or response.get("insight") or "").strip()
        if synthesis:
            return f"[synthesis] {synthesis}"

        # Fallback to raw_text if no structured response
        raw = (invocation.raw_text or "").strip()
        if len(raw) > 20:
            return f"[synthesis] {raw[:600]}"

        return ""

    @staticmethod
    def _deterministic_synthesis(members: list[ChittaMemory]) -> str:
        """Build a deterministic synthesis by extracting key sentences."""
        # Score each sentence by importance × content length heuristic
        sentences: list[tuple[float, str]] = []
        for m in members:
            content = m.content.strip()
            # Extract first meaningful sentence
            parts = re.split(r"[.!?]\s+", content)
            for part in parts[:2]:
                part = part.strip()
                if len(part) > 20:
                    sentences.append((m.importance, part))

        if not sentences:
            return ""

        # Sort by importance, take top 3
        sentences.sort(key=lambda t: t[0], reverse=True)
        key_sentences = [s for _, s in sentences[:3]]
        topics = sorted(
            {w for _, s in sentences[:5] for w in _keyword_set(s)},
            key=lambda w: sum(1 for _, s in sentences if w in s),
            reverse=True,
        )[:6]

        synthesis = (
            f"Compound insight across {len(members)} memories "
            f"(topics: {', '.join(topics[:4])}): " + " | ".join(key_sentences)
        )
        return f"[synthesis] {synthesis[:600]}"
