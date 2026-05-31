"""Business measurement — task success, conversion, deflection, CSAT, revenue.

Tokenomics measures what an outcome *cost*; this measures what it was *worth*,
by intent and release version. It closes harness-audit control #39 ("business
measurement — task success, conversion, deflection, CSAT, revenue by
intent/version") and is the numerator side of the cost-per-trusted-outcome story.

Record one :class:`OutcomeMetric` per handled outcome; :meth:`BusinessMetricsLedger.report`
rolls them up — task-success / conversion / deflection rates, average CSAT, and
total revenue — filterable by intent and version so you can compare releases.

Pure aggregation, kernel leaf.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["OutcomeMetric", "BusinessMetricsReport", "BusinessMetricsLedger"]


@dataclass(frozen=True)
class OutcomeMetric:
    """The business result of one handled outcome."""

    intent_id: str
    version: str = ""
    success: bool = False  # task completed correctly
    converted: bool = False  # led to a desired conversion
    deflected: bool = False  # resolved without human handoff
    csat: float | None = None  # 0..1 satisfaction, when collected
    revenue_cents: float = 0.0


@dataclass
class BusinessMetricsReport:
    n: int
    task_success_rate: float
    conversion_rate: float
    deflection_rate: float
    avg_csat: float | None  # None when no CSAT was collected
    revenue_cents: float


@dataclass
class BusinessMetricsLedger:
    """Accumulates :class:`OutcomeMetric`s; reports rates by intent/version."""

    _records: list[OutcomeMetric] = field(default_factory=list)

    def record(self, metric: OutcomeMetric) -> None:
        self._records.append(metric)

    def __len__(self) -> int:
        return len(self._records)

    def report(
        self, *, intent_id: str | None = None, version: str | None = None
    ) -> BusinessMetricsReport:
        rows = [
            m
            for m in self._records
            if (intent_id is None or m.intent_id == intent_id)
            and (version is None or m.version == version)
        ]
        n = len(rows)
        if not n:
            return BusinessMetricsReport(0, 0.0, 0.0, 0.0, None, 0.0)
        csats = [m.csat for m in rows if m.csat is not None]
        return BusinessMetricsReport(
            n=n,
            task_success_rate=sum(1 for m in rows if m.success) / n,
            conversion_rate=sum(1 for m in rows if m.converted) / n,
            deflection_rate=sum(1 for m in rows if m.deflected) / n,
            avg_csat=(sum(csats) / len(csats)) if csats else None,
            revenue_cents=sum(m.revenue_cents for m in rows),
        )

    def intents(self) -> list[str]:
        seen: dict[str, None] = {}
        for m in self._records:
            seen.setdefault(m.intent_id, None)
        return list(seen)
