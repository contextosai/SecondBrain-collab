"""Chitta memory system evaluation harness.

Measures four metric families:
1. Recall precision — fraction of recalled memories that are truly relevant
2. Stale-memory rate — fraction of memories decayed below usable strength
3. Contradiction rate — unresolved tensions relative to memory population
4. Context helpfulness — how much retrieved context overlaps with expected answers
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.chitta.decay import ForgettingCurve
from brain.antahkarana.chitta.store import ChittaStore
from brain.antahkarana.chitta.tension_tracker import TensionTracker
from brain.antahkarana.db import get_connection

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Golden / scenario dataclasses
# ---------------------------------------------------------------------------


@dataclass
class RecallGolden:
    """A ground-truth case for recall evaluation.

    Attributes:
        query: The recall query string.
        relevant_ids: Memory IDs that *should* be returned.
        store_types: Optional filter passed to ``recall()``.
        top_k: How many results to request.
    """

    query: str
    relevant_ids: list[str]
    store_types: list[str] | None = None
    top_k: int = 10


@dataclass
class QAPair:
    """A question-answer pair for context-helpfulness evaluation.

    Attributes:
        query: The recall query (what Buddhi would ask Chitta).
        expected_keywords: Words/phrases that a *helpful* memory should contain.
        store_types: Optional filter for recall.
        top_k: How many results to request.
    """

    query: str
    expected_keywords: list[str]
    store_types: list[str] | None = None
    top_k: int = 10


# ---------------------------------------------------------------------------
# Result dataclasses
# ---------------------------------------------------------------------------


@dataclass
class RecallMetrics:
    """Precision and recall computed over a set of ``RecallGolden`` cases."""

    precision: float = 0.0  # relevant_returned / total_returned
    recall: float = 0.0  # relevant_returned / total_relevant
    f1: float = 0.0
    per_query: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class StaleMetrics:
    """Aggregate staleness statistics."""

    total_memories: int = 0
    stale_count: int = 0
    stale_rate: float = 0.0  # stale / total
    avg_live_strength: float = 0.0
    strength_histogram: dict[str, int] = field(default_factory=dict)
    # histogram buckets: "0.0-0.2", "0.2-0.4", "0.4-0.6", "0.6-0.8", "0.8-1.0"


@dataclass
class ContradictionMetrics:
    """Contradiction / tension statistics."""

    total_memories: int = 0
    unresolved_tensions: int = 0
    resolved_tensions: int = 0
    contradiction_rate: float = 0.0  # unresolved / total_memories
    top_tensions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class HelpfulnessMetrics:
    """Context helpfulness — keyword coverage of retrieved memories."""

    avg_helpfulness: float = 0.0  # mean per-query helpfulness
    per_query: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ChittaEvalResult:
    """Aggregated result of all Chitta eval families."""

    recall: RecallMetrics | None = None
    staleness: StaleMetrics | None = None
    contradiction: ContradictionMetrics | None = None
    helpfulness: HelpfulnessMetrics | None = None

    def summary(self) -> dict[str, Any]:
        """Return a flat dict suitable for logging or CLI display."""
        out: dict[str, Any] = {}
        if self.recall:
            out["recall_precision"] = round(self.recall.precision, 4)
            out["recall_recall"] = round(self.recall.recall, 4)
            out["recall_f1"] = round(self.recall.f1, 4)
        if self.staleness:
            out["stale_rate"] = round(self.staleness.stale_rate, 4)
            out["stale_count"] = self.staleness.stale_count
            out["total_memories"] = self.staleness.total_memories
            out["avg_live_strength"] = round(self.staleness.avg_live_strength, 4)
        if self.contradiction:
            out["contradiction_rate"] = round(self.contradiction.contradiction_rate, 4)
            out["unresolved_tensions"] = self.contradiction.unresolved_tensions
        if self.helpfulness:
            out["context_helpfulness"] = round(self.helpfulness.avg_helpfulness, 4)
        return out


# ---------------------------------------------------------------------------
# Eval harness
# ---------------------------------------------------------------------------


class ChittaEvalHarness:
    """Run evaluations against a populated ChittaStore.

    All metrics are deterministic — no LLM calls required.
    """

    def __init__(
        self,
        chitta: ChittaStore,
        tension_tracker: TensionTracker | None = None,
    ) -> None:
        self._chitta = chitta
        self._tracker = tension_tracker or TensionTracker(chitta.db_path)
        self._curve = ForgettingCurve()

    # -- 1. Recall precision & recall ----------------------------------------

    def eval_recall(self, goldens: list[RecallGolden]) -> RecallMetrics:
        """Evaluate recall precision and recall over golden cases.

        For each golden, run ``chitta.recall()`` and compare returned IDs
        against the known-relevant set.
        """
        if not goldens:
            return RecallMetrics()

        total_precision = 0.0
        total_recall = 0.0
        per_query: list[dict[str, Any]] = []

        for g in goldens:
            returned = self._chitta.recall(
                query=g.query,
                store_types=g.store_types,
                top_k=g.top_k,
            )
            returned_ids = {m.id for m in returned}
            relevant_set = set(g.relevant_ids)

            true_pos = len(returned_ids & relevant_set)
            precision = true_pos / len(returned_ids) if returned_ids else 1.0
            recall = true_pos / len(relevant_set) if relevant_set else 1.0

            total_precision += precision
            total_recall += recall
            per_query.append(
                {
                    "query": g.query,
                    "precision": round(precision, 4),
                    "recall": round(recall, 4),
                    "returned": len(returned_ids),
                    "relevant_returned": true_pos,
                    "relevant_total": len(relevant_set),
                }
            )

        n = len(goldens)
        avg_p = total_precision / n
        avg_r = total_recall / n
        f1 = (2 * avg_p * avg_r / (avg_p + avg_r)) if (avg_p + avg_r) > 0 else 0.0

        return RecallMetrics(
            precision=avg_p,
            recall=avg_r,
            f1=f1,
            per_query=per_query,
        )

    # -- 2. Stale-memory rate ------------------------------------------------

    def eval_staleness(self, min_strength: float = 0.1) -> StaleMetrics:
        """Scan all memories and compute live-strength distribution."""
        with get_connection(self._chitta.db_path) as conn:
            rows = conn.execute("SELECT * FROM chitta_memories").fetchall()

        if not rows:
            return StaleMetrics()

        from brain.antahkarana.chitta.store import _row_to_memory

        histogram: dict[str, int] = {
            "0.0-0.2": 0,
            "0.2-0.4": 0,
            "0.4-0.6": 0,
            "0.6-0.8": 0,
            "0.8-1.0": 0,
        }
        stale = 0
        strength_sum = 0.0

        for row in rows:
            mem = _row_to_memory(row)
            live = self._curve.current_strength(mem)
            strength_sum += live

            if live < min_strength:
                stale += 1

            # Histogram bucket
            if live < 0.2:
                histogram["0.0-0.2"] += 1
            elif live < 0.4:
                histogram["0.2-0.4"] += 1
            elif live < 0.6:
                histogram["0.4-0.6"] += 1
            elif live < 0.8:
                histogram["0.6-0.8"] += 1
            else:
                histogram["0.8-1.0"] += 1

        total = len(rows)
        return StaleMetrics(
            total_memories=total,
            stale_count=stale,
            stale_rate=stale / total,
            avg_live_strength=strength_sum / total,
            strength_histogram=histogram,
        )

    # -- 3. Contradiction rate -----------------------------------------------

    def eval_contradictions(self) -> ContradictionMetrics:
        """Compute contradiction rate from the tensions table."""
        with get_connection(self._chitta.db_path) as conn:
            total_row = conn.execute("SELECT COUNT(*) as cnt FROM chitta_memories").fetchone()
            total_memories = total_row["cnt"] if total_row else 0

            tension_rows = conn.execute(
                "SELECT resolved, COUNT(*) as cnt FROM chitta_tensions GROUP BY resolved"
            ).fetchall()

        resolved = 0
        unresolved = 0
        for r in tension_rows:
            if r["resolved"]:
                resolved = r["cnt"]
            else:
                unresolved = r["cnt"]

        rate = unresolved / total_memories if total_memories > 0 else 0.0

        # Fetch top unresolved tensions for reporting
        top_tensions: list[dict[str, Any]] = []
        unresolved_list = self._tracker.unresolved()
        for t in unresolved_list[:5]:
            top_tensions.append(
                {
                    "id": t.id,
                    "memory_a": t.memory_a_id,
                    "memory_b": t.memory_b_id,
                    "description": t.description,
                    "severity": t.severity,
                }
            )

        return ContradictionMetrics(
            total_memories=total_memories,
            unresolved_tensions=unresolved,
            resolved_tensions=resolved,
            contradiction_rate=rate,
            top_tensions=top_tensions,
        )

    # -- 4. Context helpfulness ----------------------------------------------

    def eval_helpfulness(self, qa_pairs: list[QAPair]) -> HelpfulnessMetrics:
        """Measure how much recalled context covers expected answer keywords.

        For each QA pair, recall memories and check what fraction of
        ``expected_keywords`` appear in at least one returned memory.
        This proxies "would Buddhi find this context useful?"
        """
        if not qa_pairs:
            return HelpfulnessMetrics()

        per_query: list[dict[str, Any]] = []
        total_helpfulness = 0.0

        for qa in qa_pairs:
            returned = self._chitta.recall(
                query=qa.query,
                store_types=qa.store_types,
                top_k=qa.top_k,
            )
            # Combine all returned content into a single searchable blob
            corpus = " ".join(m.content.lower() for m in returned)

            hits = 0
            keyword_detail: dict[str, bool] = {}
            for kw in qa.expected_keywords:
                found = kw.lower() in corpus
                keyword_detail[kw] = found
                if found:
                    hits += 1

            helpfulness = hits / len(qa.expected_keywords) if qa.expected_keywords else 0.0
            total_helpfulness += helpfulness

            per_query.append(
                {
                    "query": qa.query,
                    "helpfulness": round(helpfulness, 4),
                    "keywords_found": hits,
                    "keywords_total": len(qa.expected_keywords),
                    "keyword_detail": keyword_detail,
                    "memories_returned": len(returned),
                }
            )

        avg = total_helpfulness / len(qa_pairs)
        return HelpfulnessMetrics(avg_helpfulness=avg, per_query=per_query)

    # -- Run all -------------------------------------------------------------

    def run_all(
        self,
        recall_goldens: list[RecallGolden] | None = None,
        qa_pairs: list[QAPair] | None = None,
        min_strength: float = 0.1,
    ) -> ChittaEvalResult:
        """Run all four eval families and return aggregated results."""
        result = ChittaEvalResult()

        if recall_goldens:
            result.recall = self.eval_recall(recall_goldens)
            log.info(
                "Recall eval: precision=%.3f recall=%.3f F1=%.3f",
                result.recall.precision,
                result.recall.recall,
                result.recall.f1,
            )

        result.staleness = self.eval_staleness(min_strength=min_strength)
        log.info(
            "Staleness eval: %d/%d stale (%.1f%%)",
            result.staleness.stale_count,
            result.staleness.total_memories,
            result.staleness.stale_rate * 100,
        )

        result.contradiction = self.eval_contradictions()
        log.info(
            "Contradiction eval: %d unresolved tensions (rate=%.3f)",
            result.contradiction.unresolved_tensions,
            result.contradiction.contradiction_rate,
        )

        if qa_pairs:
            result.helpfulness = self.eval_helpfulness(qa_pairs)
            log.info(
                "Helpfulness eval: avg=%.3f",
                result.helpfulness.avg_helpfulness,
            )

        return result
