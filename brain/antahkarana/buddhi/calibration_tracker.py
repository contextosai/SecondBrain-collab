"""Buddhi Calibration Tracker — measures confidence vs actual outcomes.

Records (predicted_confidence, actual_outcome) pairs and computes:

  • Brier Score  — mean squared error of probability predictions (lower = better)
  • ECE          — Expected Calibration Error across confidence buckets
  • Per-strategy breakdown (direct_answer / synthesize / search_more)

Humans are famously over-confident and poorly calibrated.  This tracker
gives SecondBrain a *quantitative* calibration error it can self-correct
through AutoTune, achieving confidence accuracy that humans cannot sustain.

The calibration data is persisted to ``buddhi_calibration_log`` in antahkarana.db.

Usage::

    tracker = CalibrationTracker(db_path)
    tracker.record(trace_id="...", confidence=0.82, outcome="accepted", strategy="direct_answer")
    report = tracker.calibration_report()
    # report.brier_score, report.ece, report.suggested_threshold
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.db import get_connection

log = logging.getLogger(__name__)

_SCHEMA_ADDENDUM = """
CREATE TABLE IF NOT EXISTS buddhi_calibration_log (
    id          TEXT PRIMARY KEY,
    trace_id    TEXT,
    confidence  REAL NOT NULL,
    outcome     TEXT NOT NULL,   -- 'accepted' | 'deferred' | 'rejected' | 'regret'
    strategy    TEXT,            -- direct_answer | synthesize | search_more
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_calib_strategy ON buddhi_calibration_log(strategy);
CREATE INDEX IF NOT EXISTS idx_calib_created  ON buddhi_calibration_log(created_at);
"""

_N_BINS = 10
_MIN_RECORDS = 10  # minimum records needed for meaningful ECE


# ── Calibration outcome mapping ───────────────────────────────────────────────
# accepted → 1 (success), rejected/regret → 0 (failure), deferred → skip


def _outcome_to_label(outcome: str) -> float | None:
    o = outcome.lower().strip()
    if o in ("accepted", "decided", "success"):
        return 1.0
    if o in ("rejected", "regret", "failed"):
        return 0.0
    return None  # deferred / unknown — skip in calibration metrics


# ── Report ────────────────────────────────────────────────────────────────────


@dataclass
class CalibrationReport:
    record_count: int = 0
    brier_score: float = 0.0  # 0 = perfect, 2 = worst; typical range [0, 1]
    ece: float = 0.0  # Expected Calibration Error [0, 1]
    mean_confidence: float = 0.0
    mean_outcome: float = 0.0  # empirical success rate
    overconfidence: float = 0.0  # mean_confidence − mean_outcome (+ = overconfident)
    per_strategy: dict[str, dict[str, float]] = field(default_factory=dict)
    suggested_threshold: float | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_count": self.record_count,
            "brier_score": round(self.brier_score, 4),
            "ece": round(self.ece, 4),
            "mean_confidence": round(self.mean_confidence, 4),
            "mean_outcome": round(self.mean_outcome, 4),
            "overconfidence": round(self.overconfidence, 4),
            "per_strategy": {
                k: {sk: round(sv, 4) for sk, sv in v.items()} for k, v in self.per_strategy.items()
            },
            "suggested_threshold": (
                round(self.suggested_threshold, 3) if self.suggested_threshold else None
            ),
            "notes": self.notes,
        }


# ── Tracker ───────────────────────────────────────────────────────────────────


class CalibrationTracker:
    """Persists and analyses Buddhi confidence calibration data."""

    def __init__(self, db_path: str) -> None:
        self._db = db_path
        self._ensure_table()

    def _ensure_table(self) -> None:
        """Create calibration table if absent (additive migration)."""
        try:
            with get_connection(self._db) as conn:
                conn.executescript(_SCHEMA_ADDENDUM)
                conn.commit()
        except Exception as exc:
            log.debug("CalibrationTracker schema init failed: %s", exc)

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def record(
        self,
        *,
        trace_id: str = "",
        confidence: float,
        outcome: str,
        strategy: str = "",
    ) -> str:
        """Persist one calibration data point. Returns the row id."""
        row_id = uuid.uuid4().hex[:16]
        try:
            with get_connection(self._db) as conn:
                conn.execute(
                    "INSERT INTO buddhi_calibration_log "
                    "(id, trace_id, confidence, outcome, strategy, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        row_id,
                        trace_id,
                        float(confidence),
                        outcome.lower().strip(),
                        strategy.lower().strip(),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                conn.commit()
        except Exception as exc:
            log.debug("CalibrationTracker.record failed: %s", exc)
            return ""
        return row_id

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------

    def brier_score(self, *, limit: int = 500) -> float:
        """Compute Brier Score = mean((confidence - outcome)²) on labeled rows."""
        pairs = self._fetch_labeled(limit=limit)
        if not pairs:
            return 0.0
        return sum((c - o) ** 2 for c, o in pairs) / len(pairs)

    def ece(self, *, n_bins: int = _N_BINS, limit: int = 500) -> float:
        """Compute Expected Calibration Error across *n_bins* confidence buckets."""
        pairs = self._fetch_labeled(limit=limit)
        if len(pairs) < _MIN_RECORDS:
            return 0.0

        bins: list[list[tuple[float, float]]] = [[] for _ in range(n_bins)]
        for conf, outcome in pairs:
            bucket = min(int(conf * n_bins), n_bins - 1)
            bins[bucket].append((conf, outcome))

        ece_sum = 0.0
        total = len(pairs)
        for bucket_pairs in bins:
            if not bucket_pairs:
                continue
            n_b = len(bucket_pairs)
            avg_conf = sum(c for c, _ in bucket_pairs) / n_b
            avg_acc = sum(o for _, o in bucket_pairs) / n_b
            ece_sum += (n_b / total) * abs(avg_conf - avg_acc)

        return ece_sum

    def calibration_report(self, *, limit: int = 500) -> CalibrationReport:
        """Full calibration report with metrics and recommendations."""
        rows = self._fetch_all(limit=limit)
        labeled = [
            (r["confidence"], _outcome_to_label(r["outcome"]))
            for r in rows
            if _outcome_to_label(r["outcome"]) is not None
        ]

        report = CalibrationReport(record_count=len(rows))
        if not labeled:
            report.notes.append("no labeled records — record() more data points")
            return report

        confs = [c for c, _ in labeled]
        outcomes = [o for _, o in labeled]

        report.mean_confidence = sum(confs) / len(confs)
        report.mean_outcome = sum(outcomes) / len(outcomes)
        report.overconfidence = report.mean_confidence - report.mean_outcome
        report.brier_score = self.brier_score(limit=limit)
        report.ece = self.ece(limit=limit)

        # Per-strategy breakdown
        by_strategy: dict[str, list[tuple[float, float]]] = {}
        for row in rows:
            lbl = _outcome_to_label(row["outcome"])
            if lbl is None:
                continue
            strat = row.get("strategy") or "unknown"
            by_strategy.setdefault(strat, []).append((row["confidence"], lbl))

        for strat, pairs in by_strategy.items():
            cs = [c for c, _ in pairs]
            os_ = [o for _, o in pairs]
            report.per_strategy[strat] = {
                "mean_confidence": sum(cs) / len(cs),
                "mean_outcome": sum(os_) / len(os_),
                "brier": sum((c - o) ** 2 for c, o in pairs) / len(pairs),
                "count": float(len(pairs)),
            }

        # Suggest threshold: the confidence value that best separates
        # successes from failures (simple bisection heuristic)
        if len(labeled) >= _MIN_RECORDS:
            success_confs = [c for c, o in labeled if o == 1.0]
            fail_confs = [c for c, o in labeled if o == 0.0]
            if success_confs and fail_confs:
                mean_success = sum(success_confs) / len(success_confs)
                mean_fail = sum(fail_confs) / len(fail_confs)
                report.suggested_threshold = round((mean_success + mean_fail) / 2.0, 3)

        # Annotate calibration quality
        if report.ece < 0.05:
            report.notes.append(f"well-calibrated (ECE={report.ece:.3f})")
        elif report.ece < 0.10:
            report.notes.append(f"acceptable calibration (ECE={report.ece:.3f})")
        else:
            report.notes.append(
                f"poor calibration — ECE={report.ece:.3f}; consider lowering learning_rate"
            )

        if report.overconfidence > 0.10:
            report.notes.append(
                f"systematically overconfident by {report.overconfidence:.2f}; "
                "raise confidence_threshold"
            )
        elif report.overconfidence < -0.10:
            report.notes.append(
                f"systematically underconfident by {abs(report.overconfidence):.2f}; "
                "lower confidence_threshold"
            )

        return report

    def stats(self) -> dict[str, Any]:
        """Quick aggregate stats."""
        with get_connection(self._db) as conn:
            row = conn.execute(
                "SELECT COUNT(*), AVG(confidence), "
                "SUM(CASE WHEN outcome='accepted' THEN 1 ELSE 0 END) "
                "FROM buddhi_calibration_log"
            ).fetchone()
        total, avg_conf, accepted = row or (0, 0.0, 0)
        return {
            "total_records": total or 0,
            "avg_confidence": round(avg_conf or 0.0, 4),
            "accepted_count": accepted or 0,
        }

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------

    def _fetch_labeled(self, *, limit: int = 500) -> list[tuple[float, float]]:
        rows = self._fetch_all(limit=limit)
        result = []
        for r in rows:
            lbl = _outcome_to_label(r["outcome"])
            if lbl is not None:
                result.append((r["confidence"], lbl))
        return result

    def _fetch_all(self, *, limit: int = 500) -> list[dict[str, Any]]:
        try:
            with get_connection(self._db) as conn:
                rows = conn.execute(
                    "SELECT confidence, outcome, strategy "
                    "FROM buddhi_calibration_log "
                    "ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        except Exception:
            return []
        return [{"confidence": r[0], "outcome": r[1], "strategy": r[2]} for r in rows]
