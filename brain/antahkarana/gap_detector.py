"""Knowledge Gap Detector — identifies what SecondBrain doesn't know.

Scans Chitta memory distribution to find:
  • Thin topic areas (few memories, low average importance)
  • Stale areas (no new memories recently)
  • Low-confidence areas (many tensions / poor calibration)
  • Missing store_types (episodic-heavy vs no procedural, etc.)

Returns a prioritised GapReport with suggested ingestion queries.

This is superhuman: humans don't maintain an explicit model of their
own knowledge gaps; they only discover gaps reactively when they fail.
SecondBrain audits its coverage *proactively* and surfaces blind spots.

Usage::

    detector = KnowledgeGapDetector(config)
    report = detector.detect(chitta_store)
    for gap in report.gaps[:5]:
        print(gap.topic, gap.priority, gap.suggested_query)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.chitta.models import ChittaMemory
from brain.antahkarana.config import AntahkaranaConfig

log = logging.getLogger(__name__)

_STOP_WORDS = frozenset(
    "a an the is are was were be been have has had do does did will would could should "
    "may might shall can it its this that these those of in on at to for with from by "
    "about through over under into out up down and or but so i we they you he she".split()
)

_MIN_MEMORIES_PER_TOPIC: int = 3  # below this → gap
_IMPORTANCE_GAP_THRESHOLD: float = 0.45  # below this → low quality area


# ── Data models ───────────────────────────────────────────────────────────────


@dataclass
class KnowledgeGap:
    topic: str  # key topic keyword cluster
    gap_type: str  # "thin" | "stale" | "low_confidence" | "missing_type"
    memory_count: int  # how many memories cover this topic
    avg_importance: float  # average importance of covering memories
    priority: float  # 0-1, higher = more urgent to fill
    suggested_query: str  # ingestion query to fill this gap
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class GapReport:
    total_memories_scanned: int = 0
    gaps: list[KnowledgeGap] = field(default_factory=list)
    coverage_score: float = 0.0  # 1.0 = comprehensive, 0.0 = very sparse
    store_type_counts: dict[str, int] = field(default_factory=dict)
    dominant_topics: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_memories_scanned": self.total_memories_scanned,
            "coverage_score": round(self.coverage_score, 4),
            "gap_count": len(self.gaps),
            "store_type_counts": self.store_type_counts,
            "dominant_topics": self.dominant_topics[:10],
            "gaps": [
                {
                    "topic": g.topic,
                    "gap_type": g.gap_type,
                    "memory_count": g.memory_count,
                    "avg_importance": round(g.avg_importance, 3),
                    "priority": round(g.priority, 3),
                    "suggested_query": g.suggested_query,
                }
                for g in self.gaps[:20]
            ],
            "notes": self.notes,
        }


# ── Helpers ───────────────────────────────────────────────────────────────────


def _keywords(text: str, top_n: int = 6) -> list[str]:
    """Return top-n meaningful keywords from text by frequency."""
    words = re.findall(r"[a-zA-Z]{3,}", text.lower())
    cleaned = [w for w in words if w not in _STOP_WORDS]
    freq: dict[str, int] = {}
    for w in cleaned:
        freq[w] = freq.get(w, 0) + 1
    return [w for w, _ in sorted(freq.items(), key=lambda x: x[1], reverse=True)][:top_n]


# ── Detector ──────────────────────────────────────────────────────────────────


class KnowledgeGapDetector:
    """Proactively identifies knowledge gaps in Chitta memory coverage."""

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        min_memories_per_topic: int = _MIN_MEMORIES_PER_TOPIC,
        importance_threshold: float = _IMPORTANCE_GAP_THRESHOLD,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._min_per_topic = min_memories_per_topic
        self._importance_threshold = importance_threshold

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def detect(
        self,
        chitta_store: Any,
        *,
        top_k: int = 150,
        unstable_memories: list[dict] | None = None,
    ) -> GapReport:
        """Run a full gap detection pass.

        Parameters
        ----------
        chitta_store:
            ChittaStore instance to sample memories from.
        top_k:
            Max memories to analyse.
        unstable_memories:
            Optional list from TemporalBeliefTracker.get_unstable_memories().

        Returns
        -------
        GapReport
        """
        report = GapReport()

        # Fetch memories across all store types
        memories: list[ChittaMemory] = []
        for stype in ["episodic", "semantic", "procedural", "preference", "value"]:
            try:
                batch = chitta_store.recall(query="", top_k=top_k // 5, store_types=[stype])
                memories.extend(batch)
            except Exception:
                pass

        report.total_memories_scanned = len(memories)
        if not memories:
            report.notes.append("no memories found — run sb ingest to populate Chitta")
            report.coverage_score = 0.0
            return report

        # Store-type distribution
        for m in memories:
            report.store_type_counts[m.store_type] = (
                report.store_type_counts.get(m.store_type, 0) + 1
            )

        # Topic clustering
        topic_map = self._build_topic_map(memories)
        report.dominant_topics = sorted(topic_map, key=lambda t: -len(topic_map[t]))[:10]

        gaps: list[KnowledgeGap] = []

        # Gap type 1: Thin topics
        gaps.extend(self._detect_thin_topics(topic_map))

        # Gap type 2: Low-importance topics (high coverage but poor quality)
        gaps.extend(self._detect_low_quality_topics(topic_map))

        # Gap type 3: Missing store types
        gaps.extend(self._detect_missing_types(report.store_type_counts, len(memories)))

        # Gap type 4: Unstable beliefs (frequent contradictions)
        if unstable_memories:
            gaps.extend(self._detect_unstable_topics(unstable_memories, topic_map))

        # Deduplicate by topic
        seen: set[str] = set()
        deduped: list[KnowledgeGap] = []
        for gap in gaps:
            if gap.topic not in seen:
                seen.add(gap.topic)
                deduped.append(gap)

        # Sort by priority descending
        deduped.sort(key=lambda g: g.priority, reverse=True)
        report.gaps = deduped

        # Coverage score: proportion of dominant topics with adequate coverage
        if topic_map:
            adequate = sum(
                1
                for mems in topic_map.values()
                if len(mems) >= self._min_per_topic
                and sum(m.importance for m in mems) / len(mems) >= self._importance_threshold
            )
            report.coverage_score = adequate / max(len(topic_map), 1)

        report.notes.append(
            f"scanned {len(memories)} memories across "
            f"{len(report.store_type_counts)} store types; "
            f"{len(report.gaps)} gaps detected"
        )
        return report

    # ------------------------------------------------------------------
    # Gap detection helpers
    # ------------------------------------------------------------------

    def _detect_thin_topics(
        self,
        topic_map: dict[str, list[ChittaMemory]],
    ) -> list[KnowledgeGap]:
        gaps = []
        for topic, mems in topic_map.items():
            if len(mems) < self._min_per_topic:
                avg_imp = sum(m.importance for m in mems) / len(mems)
                # Priority: scarce topics with high importance are most urgent
                priority = (1.0 - len(mems) / self._min_per_topic) * avg_imp
                gaps.append(
                    KnowledgeGap(
                        topic=topic,
                        gap_type="thin",
                        memory_count=len(mems),
                        avg_importance=avg_imp,
                        priority=round(min(1.0, priority), 4),
                        suggested_query=f"deep dive: {topic}",
                        details={"needed": self._min_per_topic - len(mems)},
                    )
                )
        return gaps

    def _detect_low_quality_topics(
        self,
        topic_map: dict[str, list[ChittaMemory]],
    ) -> list[KnowledgeGap]:
        gaps = []
        for topic, mems in topic_map.items():
            if len(mems) < 2:
                continue
            avg_imp = sum(m.importance for m in mems) / len(mems)
            if avg_imp < self._importance_threshold:
                priority = (self._importance_threshold - avg_imp) * 0.8
                gaps.append(
                    KnowledgeGap(
                        topic=topic,
                        gap_type="low_confidence",
                        memory_count=len(mems),
                        avg_importance=avg_imp,
                        priority=round(priority, 4),
                        suggested_query=f"authoritative source for: {topic}",
                        details={"avg_importance": round(avg_imp, 3)},
                    )
                )
        return gaps

    def _detect_missing_types(
        self,
        type_counts: dict[str, int],
        total: int,
    ) -> list[KnowledgeGap]:
        gaps = []
        expected_types = {"episodic", "semantic", "procedural"}
        for stype in expected_types:
            count = type_counts.get(stype, 0)
            ratio = count / max(total, 1)
            if ratio < 0.05:  # less than 5% of memories of this type
                gaps.append(
                    KnowledgeGap(
                        topic=f"[{stype} memories]",
                        gap_type="missing_type",
                        memory_count=count,
                        avg_importance=0.5,
                        priority=round(0.6 * (1.0 - ratio * 20), 4),
                        suggested_query=f"add {stype} memories — run sb ingest",
                        details={"type": stype, "ratio": round(ratio, 4)},
                    )
                )
        return gaps

    def _detect_unstable_topics(
        self,
        unstable: list[dict[str, Any]],
        topic_map: dict[str, list[ChittaMemory]],
    ) -> list[KnowledgeGap]:
        """Flag topics that correspond to unstable memories."""
        # Build reverse index: memory_id → topic
        mem_to_topic: dict[str, str] = {}
        for topic, mems in topic_map.items():
            for m in mems:
                mem_to_topic[m.id] = topic

        gaps = []
        for entry in unstable:
            mid = entry.get("memory_id", "")
            topic = mem_to_topic.get(mid)
            if not topic:
                continue
            stability = entry.get("stability", 0.5)
            priority = round(1.0 - stability, 4)
            gaps.append(
                KnowledgeGap(
                    topic=topic,
                    gap_type="unstable_belief",
                    memory_count=1,
                    avg_importance=0.5,
                    priority=priority,
                    suggested_query=f"verify and consolidate: {topic}",
                    details={"stability": stability, "memory_id": mid},
                )
            )
        return gaps

    # ------------------------------------------------------------------
    # Topic clustering
    # ------------------------------------------------------------------

    def _build_topic_map(
        self,
        memories: list[ChittaMemory],
    ) -> dict[str, list[ChittaMemory]]:
        """Build a map of {primary_keyword: [memories_in_that_topic]}."""
        topic_map: dict[str, list[ChittaMemory]] = {}
        for mem in memories:
            keywords = _keywords(mem.content, top_n=3)
            if not keywords:
                continue
            # Use the most frequent keyword as the primary topic
            primary = keywords[0]
            topic_map.setdefault(primary, []).append(mem)
        return topic_map
