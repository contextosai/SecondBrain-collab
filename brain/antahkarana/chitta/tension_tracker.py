"""Chitta — tension tracker: detect conflicting memories."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from brain.antahkarana.chitta.models import ChittaMemory
from brain.antahkarana.db import ensure_schema, get_connection


@dataclass
class Tension:
    """A conflict between two memories."""

    id: str
    memory_a_id: str
    memory_b_id: str
    description: str
    severity: float = 0.5
    resolved: bool = False


class TensionTracker:
    """Detect and persist tensions (contradictions) between Chitta memories.

    Reuses the same heuristic as Buddhi's ContradictionDetector but operates
    on ChittaMemory objects and persists to the chitta_tensions table.
    """

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        ensure_schema(self._db_path)

    def detect(self, memories: list[ChittaMemory]) -> list[Tension]:
        """Find tensions between the given memories."""
        tensions: list[Tension] = []
        if len(memories) < 2:
            return tensions

        for i, a in enumerate(memories):
            for b in memories[i + 1 :]:
                if a.store_type != b.store_type:
                    continue
                tension = self._check_pair(a, b)
                if tension:
                    tensions.append(tension)
        return tensions

    def persist(self, tension: Tension) -> None:
        """Write a tension to the chitta_tensions table."""
        with get_connection(self._db_path) as conn:
            conn.execute(
                """INSERT OR IGNORE INTO chitta_tensions
                   (id, memory_a_id, memory_b_id, description, severity, resolved)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    tension.id,
                    tension.memory_a_id,
                    tension.memory_b_id,
                    tension.description,
                    tension.severity,
                    int(tension.resolved),
                ),
            )
            conn.commit()

    def unresolved(self) -> list[Tension]:
        """Return all unresolved tensions."""
        with get_connection(self._db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM chitta_tensions WHERE resolved = 0 ORDER BY severity DESC"
            ).fetchall()
            return [
                Tension(
                    id=r["id"],
                    memory_a_id=r["memory_a_id"],
                    memory_b_id=r["memory_b_id"],
                    description=r["description"],
                    severity=r["severity"],
                    resolved=bool(r["resolved"]),
                )
                for r in rows
            ]

    def resolve(self, tension_id: str) -> None:
        """Mark a tension as resolved."""
        with get_connection(self._db_path) as conn:
            conn.execute("UPDATE chitta_tensions SET resolved = 1 WHERE id = ?", (tension_id,))
            conn.commit()

    @staticmethod
    def _check_pair(a: ChittaMemory, b: ChittaMemory) -> Tension | None:
        """Simple heuristic: if two memories of the same type share topic
        keywords but have different content, flag as tension."""
        a_words = set(a.content.lower().split())
        b_words = set(b.content.lower().split())
        overlap = a_words & b_words
        # Need some shared context (> 2 common words beyond stopwords)
        stopwords = {
            "the",
            "a",
            "an",
            "is",
            "are",
            "was",
            "were",
            "to",
            "of",
            "in",
            "for",
            "and",
            "or",
            "it",
        }
        meaningful_overlap = overlap - stopwords
        if len(meaningful_overlap) < 2:
            return None
        # But different enough to be contradictory
        diff_a = a_words - b_words - stopwords
        diff_b = b_words - a_words - stopwords
        if not diff_a and not diff_b:
            return None  # Identical
        # Severity based on overlap ratio
        total_unique = len(a_words | b_words)
        severity = round(len(meaningful_overlap) / max(total_unique, 1), 3)
        if severity < 0.1:
            return None
        return Tension(
            id=uuid.uuid4().hex[:16],
            memory_a_id=a.id,
            memory_b_id=b.id,
            description=f"Shared context ({', '.join(list(meaningful_overlap)[:5])}) but differing content",  # noqa: E501
            severity=min(severity, 1.0),
        )
