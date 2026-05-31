"""Memory read policy + query log — govern *reads* of durable memory.

Memory write policy already exists (``MemoryWriteValidationHook``); this is its
read-side counterpart. It closes harness-audit control #9 ("memory read policy —
memory query log with IDs, purpose, freshness, consent").

Two pieces:

* :class:`MemoryReadPolicy` gates a read — it requires the subject's consent
  (when ``require_consent``) and rejects data older than ``max_age_s`` (stale
  recall is a correctness hazard, not just a privacy one).
* :class:`MemoryReadLog` is the audit trail: every read attempt is recorded with
  the memory id, the *purpose* it was read for, its freshness, the consent flag,
  and the allow/deny decision — so "what did the agent look at, and was it
  allowed to?" is answerable after the fact.

Pure, kernel leaf — callers wire it in front of the real memory store.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = [
    "MemoryReadRequest",
    "MemoryReadDecision",
    "MemoryReadPolicy",
    "MemoryReadLog",
]


@dataclass(frozen=True)
class MemoryReadRequest:
    """One attempt to read a memory item."""

    memory_id: str
    purpose: str = ""
    age_s: float | None = None  # data age; None = unknown/timeless
    consented: bool = True
    subject_id: str = ""


@dataclass(frozen=True)
class MemoryReadDecision:
    allowed: bool
    reason: str = ""


@dataclass(frozen=True)
class MemoryReadPolicy:
    """Gate a memory read on consent and freshness.

    ``max_age_s=None`` disables the freshness gate. ``require_consent=False``
    disables the consent gate (e.g. the agent's own working memory).
    """

    require_consent: bool = True
    max_age_s: float | None = None

    def evaluate(self, request: MemoryReadRequest) -> MemoryReadDecision:
        if self.require_consent and not request.consented:
            return MemoryReadDecision(False, "no consent recorded for this read")
        if (
            self.max_age_s is not None
            and request.age_s is not None
            and request.age_s > self.max_age_s
        ):
            return MemoryReadDecision(
                False, f"data is stale ({request.age_s:g}s > {self.max_age_s:g}s)"
            )
        return MemoryReadDecision(True, "")


@dataclass
class MemoryReadLog:
    """Append-only query log pairing each read request with its decision."""

    entries: list[tuple[MemoryReadRequest, MemoryReadDecision]] = field(default_factory=list)

    def record(
        self, request: MemoryReadRequest, decision: MemoryReadDecision
    ) -> MemoryReadDecision:
        self.entries.append((request, decision))
        return decision

    def gate(self, policy: MemoryReadPolicy, request: MemoryReadRequest) -> MemoryReadDecision:
        """Evaluate *request* under *policy* and record the outcome in one call."""
        return self.record(request, policy.evaluate(request))

    def for_memory(self, memory_id: str) -> list[tuple[MemoryReadRequest, MemoryReadDecision]]:
        return [(r, d) for (r, d) in self.entries if r.memory_id == memory_id]

    def denied(self) -> list[tuple[MemoryReadRequest, MemoryReadDecision]]:
        return [(r, d) for (r, d) in self.entries if not d.allowed]
