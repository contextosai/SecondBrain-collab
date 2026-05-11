"""Episodic → Semantic Consolidation Pipeline.

Converts frequently-recurring episodic memories into durable semantic facts.
This mirrors what the human hippocampus does during slow-wave sleep — but
SecondBrain runs it on-demand and with quantitative recurrence thresholds.

Algorithm:
  1. Fetch recent episodic memories from ChittaStore (up to ``max_batch``).
  2. Cluster by keyword overlap (Jaccard ≥ ``similarity_threshold``).
  3. For each cluster that appears ``min_recurrence`` or more times:
     - Generate a semantic fact (LLM or deterministic summary).
     - Store it as a ``semantic`` memory in ChittaStore.
     - Mark source episodic memories as ``consolidated=True`` in metadata.

Usage::

    pipeline = ConsolidationPipeline(config)
    result = pipeline.run(chitta_store, llm_provider=provider)
    # result.promoted  — list of new semantic memory IDs
    # result.clusters  — number of clusters found
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.utils.text_clustering import (
    cluster as _tc_cluster,
)
from brain.antahkarana.utils.text_clustering import (
    dominant_topic as _tc_dominant_topic,
)

log = logging.getLogger(__name__)

_DEFAULT_SIMILARITY: float = 0.25
_DEFAULT_MIN_RECURRENCE: int = 2
_DEFAULT_MAX_BATCH: int = 50


@dataclass
class ConsolidationResult:
    promoted: list[str] = field(default_factory=list)  # new semantic memory IDs
    clusters: int = 0
    source_count: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "promoted": self.promoted,
            "clusters": self.clusters,
            "source_count": self.source_count,
            "notes": self.notes,
        }


class ConsolidationPipeline:
    """Promotes recurring episodic memories to semantic facts."""

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        similarity_threshold: float | None = None,
        min_recurrence: int | None = None,
        max_batch: int | None = None,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._sim = (
            similarity_threshold if similarity_threshold is not None else (_DEFAULT_SIMILARITY)
        )
        self._min_recurrence = (
            min_recurrence
            if min_recurrence is not None
            else (
                self._config.chitta_consolidation_min_recurrence
                if config
                else _DEFAULT_MIN_RECURRENCE
            )
        )
        self._max_batch = (
            max_batch
            if max_batch is not None
            else (self._config.chitta_consolidation_max_batch if config else _DEFAULT_MAX_BATCH)
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(
        self,
        chitta_store: Any,
        *,
        llm_provider: Any = None,
        ctx: Any = None,
    ) -> ConsolidationResult:
        """Run one consolidation pass.

        Parameters
        ----------
        chitta_store:
            ChittaStore (multi-store memory) with ``recall()`` and ``store()`` methods.
        llm_provider:
            Optional LLMProvider for richer synthesis prompts.
        ctx:
            Optional shared layer context.
        """
        result = ConsolidationResult()

        # 1. Fetch recent episodic memories
        try:
            episodes = chitta_store.recall(
                query="", store_types=["episodic"], top_k=self._max_batch
            )
        except Exception as exc:
            result.notes.append(f"episodic recall failed: {exc}")
            return result

        if not episodes:
            result.notes.append("no episodic memories to consolidate")
            return result

        result.source_count = len(episodes)

        # 2. Cluster by keyword overlap
        clusters = self._cluster(episodes)
        result.clusters = len(clusters)

        # 3. Promote qualifying clusters
        for cluster in clusters:
            if len(cluster) < self._min_recurrence:
                continue
            memory_id = self._promote_cluster(
                cluster, chitta_store, llm_provider=llm_provider, ctx=ctx
            )
            if memory_id:
                result.promoted.append(memory_id)

        result.notes.append(
            f"consolidated {len(episodes)} episodes into {result.clusters} clusters; "
            f"promoted {len(result.promoted)} to semantic"
        )
        log.info(
            "consolidation: %d episodes → %d clusters → %d semantic promotions",
            len(episodes),
            result.clusters,
            len(result.promoted),
        )
        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _cluster(self, memories: list[Any]) -> list[list[Any]]:
        """Greedy single-linkage clustering — delegates to shared utility."""
        return _tc_cluster(
            memories,
            key=lambda m: str(getattr(m, "content", "")),
            threshold=self._sim,
        )

    def _promote_cluster(
        self,
        cluster: list[Any],
        chitta_store: Any,
        *,
        llm_provider: Any,
        ctx: Any,
    ) -> str | None:
        """Synthesize cluster → semantic memory, return new memory ID or None."""
        avg_importance = sum(getattr(m, "importance", 0.5) for m in cluster) / len(cluster)
        # Semantic importance = average + recurrence bonus, capped at 1.0
        semantic_importance = min(1.0, avg_importance + 0.05 * len(cluster))

        # Build content
        content = self._synthesize_content(cluster, llm_provider=llm_provider, ctx=ctx)
        if not content.strip():
            return None

        source_ids = [str(getattr(m, "id", "")) for m in cluster]
        metadata = {
            "consolidation": True,
            "source_ids": source_ids,
            "cluster_size": len(cluster),
            "method": "episodic_consolidation",
        }

        try:
            memory_id = chitta_store.store(
                content=content,
                store_type="semantic",
                importance=round(semantic_importance, 4),
                metadata=metadata,
            )
            # Mark sources as consolidated
            for mem in cluster:
                try:
                    mid = getattr(mem, "id", None)
                    if mid and hasattr(chitta_store, "update_metadata"):
                        chitta_store.update_metadata(
                            mid, {"consolidated": True, "promoted_to": memory_id}
                        )
                except Exception:
                    pass
            return memory_id
        except Exception as exc:
            log.debug("consolidation store failed: %s", exc)
            return None

    def _synthesize_content(
        self,
        cluster: list[Any],
        *,
        llm_provider: Any,
        ctx: Any,
    ) -> str:
        """Generate semantic fact from cluster — LLM if available, else deterministic."""
        snippets = [str(getattr(m, "content", ""))[:200] for m in cluster[:5]]
        topic = _tc_dominant_topic(cluster, key=lambda m: str(getattr(m, "content", "")))

        if llm_provider is not None or (ctx and ctx.get("llm_provider")):
            try:
                import json

                from brain.antahkarana.prompting import complete_json_prompt

                invocation = complete_json_prompt(
                    "antahkarana.chitta.consolidation",
                    variables={
                        "snippets_json": json.dumps(snippets, default=str),
                        "cluster_size": str(len(cluster)),
                        "topic": topic,
                    },
                    ctx=ctx or {"llm_provider": llm_provider},
                )
                response = invocation.response or {}
                fact = str(response.get("fact") or response.get("summary") or "").strip()
                if fact:
                    return fact
            except Exception:
                pass

        # Deterministic fallback: bullet list
        lines = [f"- {s.strip()}" for s in snippets if s.strip()]
        header = f"[Consolidated from {len(cluster)} episodes about: {topic}]"
        return header + "\n" + "\n".join(lines)
