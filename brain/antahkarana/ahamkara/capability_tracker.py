"""Ahamkara Domain Capability Tracker.

Tracks what SecondBrain is reliably good at (and bad at) across decision
domains — then feeds domain-adjusted confidence back to Buddhi.

Humans have poor metacognitive accuracy about their own domain competence
(Dunning-Kruger et al.).  This module provides *quantified, evidence-based*
capability scores per domain, stored in the Ahamkara DB.

Mechanism:
  1. After each Buddhi decision, record (domain, confidence, outcome).
  2. Periodically compute per-domain accuracy = mean(outcome | domain).
  3. Expose ``domain_confidence_adjustment(domain)`` for Buddhi to call:
     positive adjustment if historically accurate, negative if unreliable.

DB storage: extends ``ahamkara_self_model`` DB or adds ``ahamkara_capabilities``
table via additive schema migration.

Usage::

    tracker = DomainCapabilityTracker(db_path)
    tracker.record("architecture", confidence=0.82, outcome="success")
    adj = tracker.domain_adjustment("architecture")  # e.g. +0.05
    report = tracker.capability_report()
    # report.domains  — {domain: DomainStats}
    # report.top_domains, report.weak_domains
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.db import get_connection

log = logging.getLogger(__name__)

_SCHEMA: str = """
CREATE TABLE IF NOT EXISTS ahamkara_capabilities (
    id          TEXT PRIMARY KEY,
    domain      TEXT NOT NULL,
    confidence  REAL NOT NULL,
    outcome     TEXT NOT NULL,   -- 'success' | 'failure' | 'deferred'
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_capabilities_domain ON ahamkara_capabilities(domain);
"""

_MIN_SAMPLES: int = 3  # minimum records before reporting a domain
_MAX_ADJ: float = 0.15  # maximum confidence adjustment in either direction


@dataclass
class DomainStats:
    domain: str
    sample_count: int
    accuracy: float  # mean(outcome == success)
    avg_confidence: float
    calibration_error: float  # |accuracy - avg_confidence|

    @property
    def adjustment(self) -> float:
        """Confidence adjustment Buddhi should apply for this domain."""
        if self.sample_count < _MIN_SAMPLES:
            return 0.0
        # If we're consistently right with claimed confidence → no adjustment
        # If we're overconfident (confidence > accuracy) → negative adjustment
        # If underconfident → positive adjustment
        raw = self.accuracy - self.avg_confidence
        return round(max(-_MAX_ADJ, min(_MAX_ADJ, raw * 0.5)), 4)


@dataclass
class CapabilityReport:
    domains: dict[str, DomainStats] = field(default_factory=dict)
    top_domains: list[str] = field(default_factory=list)
    weak_domains: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domains": {
                k: {
                    "sample_count": v.sample_count,
                    "accuracy": round(v.accuracy, 4),
                    "avg_confidence": round(v.avg_confidence, 4),
                    "calibration_error": round(v.calibration_error, 4),
                    "adjustment": v.adjustment,
                }
                for k, v in self.domains.items()
            },
            "top_domains": self.top_domains,
            "weak_domains": self.weak_domains,
            "notes": self.notes,
        }


class DomainCapabilityTracker:
    """Record decision outcomes per domain and compute calibration adjustments."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._ensure_schema()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def record(
        self,
        domain: str,
        *,
        confidence: float,
        outcome: str,  # "success" | "failure" | "deferred"
    ) -> str:
        """Record one decision outcome for a domain.

        Returns the row id.
        """
        import uuid

        row_id = uuid.uuid4().hex[:16]
        outcome_norm = outcome.lower().strip()
        if outcome_norm not in ("success", "failure", "deferred"):
            outcome_norm = "deferred"

        try:
            with get_connection(self._db_path) as conn:
                conn.execute(
                    "INSERT INTO ahamkara_capabilities (id, domain, confidence, outcome) "
                    "VALUES (?, ?, ?, ?)",
                    (row_id, domain.lower().strip(), round(float(confidence), 4), outcome_norm),
                )
                conn.commit()
        except Exception as exc:
            log.debug("capability_tracker record failed: %s", exc)

        return row_id

    def domain_adjustment(self, domain: str, *, limit: int = 100) -> float:
        """Return the confidence adjustment Buddhi should apply for this domain.

        Positive → underconfident (boost confidence).
        Negative → overconfident (reduce confidence).
        Zero → insufficient data or well-calibrated.
        """
        stats = self._compute_stats(domain.lower().strip(), limit=limit)
        if stats is None:
            return 0.0
        return stats.adjustment

    def capability_report(self, *, min_samples: int = _MIN_SAMPLES) -> CapabilityReport:
        """Compute per-domain stats and identify top/weak domains."""
        try:
            with get_connection(self._db_path) as conn:
                rows = conn.execute("SELECT DISTINCT domain FROM ahamkara_capabilities").fetchall()
        except Exception:
            return CapabilityReport(notes=["DB unavailable"])

        all_domains = [r[0] for r in rows]
        report = CapabilityReport()

        for domain in all_domains:
            stats = self._compute_stats(domain, limit=200)
            if stats is None or stats.sample_count < min_samples:
                continue
            report.domains[domain] = stats

        if report.domains:
            by_accuracy = sorted(report.domains.items(), key=lambda x: x[1].accuracy, reverse=True)
            report.top_domains = [d for d, s in by_accuracy if s.accuracy >= 0.7][:3]
            report.weak_domains = [d for d, s in by_accuracy if s.accuracy < 0.4][:3]

        report.notes.append(f"tracked {len(report.domains)} domains")
        return report

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _compute_stats(self, domain: str, *, limit: int) -> DomainStats | None:
        try:
            with get_connection(self._db_path) as conn:
                rows = conn.execute(
                    "SELECT confidence, outcome FROM ahamkara_capabilities "
                    "WHERE domain = ? ORDER BY created_at DESC LIMIT ?",
                    (domain, limit),
                ).fetchall()
        except Exception:
            return None

        if not rows:
            return None

        confidences = [float(r[0]) for r in rows]
        outcomes = [str(r[1]) for r in rows]

        success_vals = [1.0 if o == "success" else 0.0 for o in outcomes if o != "deferred"]
        if not success_vals:
            return None

        accuracy = sum(success_vals) / len(success_vals)
        avg_conf = sum(confidences) / len(confidences)

        return DomainStats(
            domain=domain,
            sample_count=len(rows),
            accuracy=round(accuracy, 4),
            avg_confidence=round(avg_conf, 4),
            calibration_error=round(abs(accuracy - avg_conf), 4),
        )

    def _ensure_schema(self) -> None:
        try:
            with get_connection(self._db_path) as conn:
                for stmt in _SCHEMA.strip().split(";"):
                    stmt = stmt.strip()
                    if stmt:
                        conn.execute(stmt)
                conn.commit()
        except Exception as exc:
            log.debug("capability_tracker schema init failed: %s", exc)
