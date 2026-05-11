"""Cross-Session Pattern Detector — elevate persistent concerns.

Humans must manually recall "I've been thinking about X for weeks."
SecondBrain scans Chitta across all episodic memories from multiple
distinct sessions and automatically identifies topics that recur persistently.

When a topic cluster appears in memories tagged with ≥ ``min_sessions``
distinct session IDs, it is elevated as a "persistent concern" semantic
memory with high importance.  This gives Buddhi and Manas long-range
context that a within-session view would miss.

Algorithm:
  1. Fetch episodic memories with session_id metadata.
  2. Group by topic (Jaccard clusters).
  3. For each cluster spanning ≥ min_sessions: emit a persistent-concern
     semantic memory.
  4. Return PatternReport with created IDs and cluster summaries.

Usage::

    detector = CrossSessionPatternDetector(config)
    report = detector.run(chitta_store, llm_provider=provider)
    # report.persistent_concerns   — list of new semantic memory IDs
    # report.pattern_summaries     — {topic: [session_ids]}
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

_DEFAULT_MIN_SESSIONS: int = 2
_DEFAULT_SIM_THRESHOLD: float = 0.20
_DEFAULT_MAX_CONCERNS: int = 10  # cap to avoid semantic memory flood


@dataclass
class PatternReport:
    persistent_concerns: list[str] = field(default_factory=list)  # new memory IDs
    pattern_summaries: dict[str, list[str]] = field(default_factory=dict)  # topic → session_ids
    clusters_found: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "persistent_concerns": self.persistent_concerns,
            "pattern_summaries": self.pattern_summaries,
            "clusters_found": self.clusters_found,
            "notes": self.notes,
        }


class CrossSessionPatternDetector:
    """Detect recurring topics across Chitta sessions and elevate them."""

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        min_sessions: int = _DEFAULT_MIN_SESSIONS,
        similarity_threshold: float = _DEFAULT_SIM_THRESHOLD,
        max_concerns: int = _DEFAULT_MAX_CONCERNS,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._min_sessions = min_sessions
        self._sim = similarity_threshold
        self._max_concerns = max_concerns

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(
        self,
        chitta_store: Any,
        *,
        llm_provider: Any = None,
        ctx: Any = None,
        top_k: int = 300,
    ) -> PatternReport:
        """Scan chitta_store and emit persistent-concern semantic memories.

        Parameters
        ----------
        chitta_store:
            ChittaStore with ``recall()`` and ``store()`` methods.
        llm_provider:
            Optional LLMProvider for richer synthesis prompts.
        ctx:
            Shared layer context (for LLM provider injection).
        top_k:
            Max episodic memories to scan.
        """
        report = PatternReport()

        # Fetch episodic memories
        try:
            episodes = chitta_store.recall(query="", store_types=["episodic"], top_k=top_k)
        except Exception as exc:
            report.notes.append(f"episodic recall failed: {exc}")
            return report

        if not episodes:
            report.notes.append("no episodic memories to scan")
            return report

        # Cluster by keyword overlap
        clusters = self._cluster(episodes)
        report.clusters_found = len(clusters)

        concerns_created = 0
        for cluster in clusters:
            if concerns_created >= self._max_concerns:
                break

            session_ids = self._distinct_sessions(cluster)
            if len(session_ids) < self._min_sessions:
                continue

            topic = _tc_dominant_topic(cluster, key=lambda m: str(getattr(m, "content", "")))
            memory_id = self._create_concern(
                cluster,
                session_ids,
                topic,
                chitta_store=chitta_store,
                llm_provider=llm_provider,
                ctx=ctx,
            )
            if memory_id:
                report.persistent_concerns.append(memory_id)
                report.pattern_summaries[topic] = list(session_ids)
                concerns_created += 1

        report.notes.append(
            f"scanned {len(episodes)} episodes across clusters={len(clusters)}; "
            f"elevated {len(report.persistent_concerns)} persistent concerns"
        )
        log.info(
            "cross_session_patterns: episodes=%d clusters=%d concerns=%d",
            len(episodes),
            len(clusters),
            len(report.persistent_concerns),
        )
        return report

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

    @staticmethod
    def _distinct_sessions(cluster: list[Any]) -> set[str]:
        """Collect distinct session IDs from cluster metadata."""
        sessions: set[str] = set()
        for mem in cluster:
            meta = getattr(mem, "metadata", {}) or {}
            sid = None
            if isinstance(meta, dict):
                sid = meta.get("session_id") or meta.get("session")
            if sid:
                sessions.add(str(sid))
        return sessions

    def _create_concern(
        self,
        cluster: list[Any],
        session_ids: set[str],
        topic: str,
        *,
        chitta_store: Any,
        llm_provider: Any,
        ctx: Any,
    ) -> str | None:
        """Create a persistent-concern semantic memory."""
        snippets = [str(getattr(m, "content", ""))[:150] for m in cluster[:4]]
        content = self._synthesize(
            snippets,
            topic,
            session_ids,
            llm_provider=llm_provider,
            ctx=ctx,
        )
        if not content.strip():
            return None

        importance = min(1.0, 0.55 + 0.05 * len(session_ids))  # more sessions → higher
        metadata = {
            "persistent_concern": True,
            "session_ids": list(session_ids),
            "cluster_size": len(cluster),
            "topic": topic,
        }
        try:
            return chitta_store.store(
                content=content,
                store_type="semantic",
                importance=round(importance, 4),
                metadata=metadata,
            )
        except Exception as exc:
            log.debug("pattern_detector store failed: %s", exc)
            return None

    def _synthesize(
        self,
        snippets: list[str],
        topic: str,
        session_ids: set[str],
        *,
        llm_provider: Any,
        ctx: Any,
    ) -> str:
        """LLM synthesis with deterministic fallback."""
        if llm_provider is not None or (ctx and ctx.get("llm_provider")):
            try:
                import json

                from brain.antahkarana.prompting import complete_json_prompt

                invocation = complete_json_prompt(
                    "antahkarana.chitta.pattern",
                    variables={
                        "topic": topic,
                        "session_count": str(len(session_ids)),
                        "snippets_json": json.dumps(snippets, default=str),
                    },
                    ctx=ctx or {"llm_provider": llm_provider},
                )
                response = invocation.response or {}
                text = str(response.get("concern") or response.get("summary") or "").strip()
                if text:
                    return text
            except Exception:
                pass

        # Deterministic: header + bullets
        header = f"[Persistent concern across {len(session_ids)} sessions — topic: {topic}]"
        bullets = "\n".join(f"- {s.strip()}" for s in snippets if s.strip())
        return f"{header}\n{bullets}"
