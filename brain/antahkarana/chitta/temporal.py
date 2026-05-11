"""Temporal Belief Tracker — contradiction detection and belief stability scoring.

When a new Chitta memory is stored, this module checks whether it contradicts
any existing memories on the same topic.  Contradictions are written to the
``chitta_tensions`` table (already part of the schema).

Belief *stability* is derived from the tension graph: a memory with many
unresolved contradictions is unstable — meaning its truth value is uncertain.
Unstable memories are surfaced to Viveka as low-confidence sources.

This exceeds human metacognition: humans rarely track *which* of their beliefs
contradict which others; SecondBrain maintains a continuous contradiction graph.

Usage::

    tracker = TemporalBeliefTracker(db_path)
    tensions = tracker.scan_new_memory(new_memory, existing_memories)
    stability = tracker.stability_score(memory_id)
    unstable = tracker.get_unstable_memories(threshold=0.4)
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.chitta.models import ChittaMemory
from brain.antahkarana.db import get_connection
from brain.antahkarana.utils.text_clustering import jaccard as _jaccard
from brain.antahkarana.utils.text_clustering import keywords as _kw

log = logging.getLogger(__name__)

# ── Negation patterns that signal a direct contradiction ─────────────────────
_NEG_PATTERNS = [
    re.compile(r"\bnot\b", re.I),
    re.compile(r"\bnever\b", re.I),
    re.compile(r"\bno\b", re.I),
    re.compile(r"\bfalse\b", re.I),
    re.compile(r"\bincorrect\b", re.I),
    re.compile(r"\bwrong\b", re.I),
    re.compile(r"\binvalid\b", re.I),
    re.compile(r"\buntrue\b", re.I),
]

_MIN_OVERLAP: float = 0.25  # Jaccard threshold for "same topic" detection
_STABILITY_DECAY: float = 0.15  # each unresolved tension reduces stability by this


# ── Data models ───────────────────────────────────────────────────────────────


@dataclass
class TensionRecord:
    id: str
    memory_a_id: str
    memory_b_id: str
    description: str
    severity: float
    resolved: bool


# ── Helpers ───────────────────────────────────────────────────────────────────


def _has_negation(text: str) -> bool:
    return any(p.search(text) for p in _NEG_PATTERNS)


def _contradiction_severity(mem_a: ChittaMemory, mem_b: ChittaMemory) -> float | None:
    """Return contradiction severity [0,1] if contradiction detected, else None."""
    kw_a = _kw(mem_a.content)
    kw_b = _kw(mem_b.content)

    overlap = _jaccard(kw_a, kw_b)
    if overlap < _MIN_OVERLAP:
        return None  # different topics — not a contradiction

    # Direct negation: one has negation, the other doesn't, yet same topic
    neg_a = _has_negation(mem_a.content)
    neg_b = _has_negation(mem_b.content)

    if neg_a != neg_b:  # one is negated, the other isn't
        # Severity scales with topical overlap
        return min(1.0, overlap * 2.0)

    # Opposing numeric claims (e.g. "70%" vs "30%") — simple heuristic
    nums_a = set(re.findall(r"\d+(?:\.\d+)?", mem_a.content))
    nums_b = set(re.findall(r"\d+(?:\.\d+)?", mem_b.content))
    if nums_a and nums_b and not nums_a & nums_b and overlap > 0.35:
        return min(0.7, overlap)

    return None


# ── Main class ────────────────────────────────────────────────────────────────


class TemporalBeliefTracker:
    """Contradiction detection + belief stability for Chitta memories."""

    def __init__(self, db_path: str) -> None:
        self._db = db_path

    # ------------------------------------------------------------------
    # Contradiction scanning
    # ------------------------------------------------------------------

    def scan_new_memory(
        self,
        new_memory: ChittaMemory,
        existing_memories: list[ChittaMemory],
    ) -> list[TensionRecord]:
        """Detect contradictions between *new_memory* and *existing_memories*.

        Writes any detected contradictions to ``chitta_tensions`` and
        returns the list of recorded TensionRecords.
        """
        tensions: list[TensionRecord] = []
        for existing in existing_memories:
            if existing.id == new_memory.id:
                continue
            severity = _contradiction_severity(new_memory, existing)
            if severity is None:
                continue

            tension = TensionRecord(
                id=uuid.uuid4().hex[:16],
                memory_a_id=new_memory.id,
                memory_b_id=existing.id,
                description=self._describe(new_memory, existing),
                severity=severity,
                resolved=False,
            )
            self._write_tension(tension)
            tensions.append(tension)
            log.debug(
                "belief tension detected: %s ↔ %s (severity=%.2f)",
                new_memory.id,
                existing.id,
                severity,
            )

        return tensions

    def resolve_tension(self, tension_id: str) -> None:
        """Mark a tension as resolved (e.g. when contradicted memory is superseded)."""
        with get_connection(self._db) as conn:
            conn.execute(
                "UPDATE chitta_tensions SET resolved=1 WHERE id=?",
                (tension_id,),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Stability scoring
    # ------------------------------------------------------------------

    def stability_score(self, memory_id: str) -> float:
        """Compute belief stability for one memory: 1.0=stable, 0.0=highly contested.

        Stability = 1.0 − sum(severity_i × decay) for all unresolved tensions
        involving this memory.
        """
        tensions = self._fetch_tensions_for(memory_id)
        unresolved = [t for t in tensions if not t.resolved]
        if not unresolved:
            return 1.0

        reduction = sum(t.severity * _STABILITY_DECAY for t in unresolved)
        return max(0.0, 1.0 - reduction)

    def get_unstable_memories(
        self,
        *,
        threshold: float = 0.5,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return memories with stability score below *threshold*.

        Returns list of dicts: {memory_id, tension_count, stability}.
        """
        with get_connection(self._db) as conn:
            rows = conn.execute(
                """
                SELECT memory_a_id AS mid, COUNT(*) AS cnt, AVG(severity) AS avg_sev
                FROM chitta_tensions
                WHERE resolved = 0
                GROUP BY memory_a_id
                UNION ALL
                SELECT memory_b_id AS mid, COUNT(*) AS cnt, AVG(severity) AS avg_sev
                FROM chitta_tensions
                WHERE resolved = 0
                GROUP BY memory_b_id
                """,
            ).fetchall()

        # Aggregate: a memory may appear in both sides of the union
        agg: dict[str, dict[str, Any]] = {}
        for row in rows:
            mid = row[0]
            if mid not in agg:
                agg[mid] = {"tension_count": 0, "total_severity": 0.0}
            agg[mid]["tension_count"] += row[1]
            agg[mid]["total_severity"] += row[2] * row[1]

        result = []
        for mid, data in agg.items():
            n = data["tension_count"]
            avg_sev = data["total_severity"] / n
            stability = max(0.0, 1.0 - avg_sev * _STABILITY_DECAY * n)
            if stability < threshold:
                result.append(
                    {
                        "memory_id": mid,
                        "tension_count": n,
                        "stability": round(stability, 4),
                    }
                )

        result.sort(key=lambda x: x["stability"])
        return result[:limit]

    def tension_summary(self) -> dict[str, Any]:
        """Quick stats on the tension graph."""
        with get_connection(self._db) as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN resolved=0 THEN 1 ELSE 0 END) AS active,
                       AVG(severity) AS avg_severity
                FROM chitta_tensions
                """,
            ).fetchone()

        return {
            "total_tensions": row[0] or 0,
            "active_tensions": row[1] or 0,
            "avg_severity": round(row[2] or 0.0, 4),
        }

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    def _write_tension(self, tension: TensionRecord) -> None:
        with get_connection(self._db) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO chitta_tensions "
                "(id, memory_a_id, memory_b_id, description, severity, resolved, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    tension.id,
                    tension.memory_a_id,
                    tension.memory_b_id,
                    tension.description,
                    tension.severity,
                    1 if tension.resolved else 0,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()

    def _fetch_tensions_for(self, memory_id: str) -> list[TensionRecord]:
        with get_connection(self._db) as conn:
            rows = conn.execute(
                "SELECT id, memory_a_id, memory_b_id, description, severity, resolved "
                "FROM chitta_tensions "
                "WHERE (memory_a_id=? OR memory_b_id=?)",
                (memory_id, memory_id),
            ).fetchall()
        return [
            TensionRecord(
                id=r[0],
                memory_a_id=r[1],
                memory_b_id=r[2],
                description=r[3],
                severity=float(r[4]),
                resolved=bool(r[5]),
            )
            for r in rows
        ]

    @staticmethod
    def _describe(mem_a: ChittaMemory, mem_b: ChittaMemory) -> str:
        a_short = mem_a.content[:80].replace("\n", " ")
        b_short = mem_b.content[:80].replace("\n", " ")
        return f"Possible contradiction: '{a_short}' vs '{b_short}'"
