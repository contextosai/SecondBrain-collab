"""Contradiction ledger — record and resolve conflicting facts.

Memory supersession exists (soft-delete + version chains), but there's no
explicit record of *why* one fact replaced another. This ledger makes conflicts
first-class: when two facts about the same subject disagree, record it, then
resolve it — by recency (newer supersedes), by letting both coexist, or by
escalating. It closes harness-audit control #11 ("contradiction handling —
conflict records with recency and supersession rules").

The audit value is the trail: "fact A said X, fact B said Y, B superseded A at
T because it was newer" is a queryable record, not a silent overwrite.

Pure, kernel leaf.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

__all__ = ["Resolution", "Contradiction", "ContradictionLedger"]

Resolution = Literal[
    "unresolved",
    "supersede_a_by_b",  # b is authoritative, a retired
    "supersede_b_by_a",  # a is authoritative, b retired
    "coexist",  # both valid (e.g. different contexts)
    "escalate",  # needs human judgment
]


@dataclass
class Contradiction:
    """A recorded conflict between two facts about one subject."""

    subject: str
    fact_a: str
    fact_b: str
    contradiction_id: str = field(default_factory=lambda: f"contra_{uuid4().hex[:12]}")
    resolution: Resolution = "unresolved"
    rationale: str = ""

    @property
    def resolved(self) -> bool:
        return self.resolution != "unresolved"


@dataclass
class ContradictionLedger:
    """Records conflicts and applies recency/supersession resolution."""

    entries: list[Contradiction] = field(default_factory=list)

    def record(self, subject: str, fact_a: str, fact_b: str) -> Contradiction:
        c = Contradiction(subject=subject, fact_a=fact_a, fact_b=fact_b)
        self.entries.append(c)
        return c

    def get(self, contradiction_id: str) -> Contradiction | None:
        return next((c for c in self.entries if c.contradiction_id == contradiction_id), None)

    def resolve_by_recency(
        self, contradiction_id: str, *, a_at: str, b_at: str
    ) -> Contradiction | None:
        """Resolve by timestamp — the more recent fact supersedes the older one.

        Timestamps are compared as ISO-8601 strings (lexicographic = chronological).
        Equal timestamps escalate (can't pick a winner).
        """
        c = self.get(contradiction_id)
        if c is None:
            return None
        if b_at > a_at:
            c.resolution = "supersede_a_by_b"
            c.rationale = f"b ({b_at}) is newer than a ({a_at})"
        elif a_at > b_at:
            c.resolution = "supersede_b_by_a"
            c.rationale = f"a ({a_at}) is newer than b ({b_at})"
        else:
            c.resolution = "escalate"
            c.rationale = "equal timestamps — cannot resolve by recency"
        return c

    def resolve(
        self, contradiction_id: str, resolution: Resolution, *, rationale: str = ""
    ) -> Contradiction | None:
        c = self.get(contradiction_id)
        if c is None:
            return None
        c.resolution = resolution
        c.rationale = rationale
        return c

    def unresolved(self) -> list[Contradiction]:
        return [c for c in self.entries if not c.resolved]

    def for_subject(self, subject: str) -> list[Contradiction]:
        return [c for c in self.entries if c.subject == subject]
