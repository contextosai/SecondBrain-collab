"""AutoTune Engine — self-calibrates AntahkaranaConfig from real outcomes.

Reads from Manas salience logs, Karma ledger, and Decision store to derive:

  ┌─ Salience weights    ←─ correlation(signal, accepted_outcome)
  ├─ Confidence threshold ←─ midpoint(mean_regret_conf, mean_ok_conf)
  ├─ Salience threshold  ←─ (accepted_rate, defer_rate) calibration
  └─ Memory bridge floor ←─ memory recall utility (hit rate)

This is what makes SecondBrain superhuman: it tunes *its own attention and
judgement* from feedback — something human cognition cannot reliably do.

Usage:
    engine = AutoTuneEngine(config)
    report = engine.calibrate(db_path, karma_ledger=kl, decision_store=ds)
    if report.quality_score < 0.8:
        new_config = report.apply(config)
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.db import get_connection

log = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────
_MIN_SAMPLES: int = 15  # minimum rows needed to compute meaningful stats
_LEARNING_RATE: float = 0.15  # how aggressively to blend toward new weights
_WEIGHT_KEYS = ("recency", "relevance", "novelty", "urgency", "open_loop", "goal_align")

# ── Report ────────────────────────────────────────────────────────────────────


@dataclass
class TuneReport:
    """Outcome of one AutoTune calibration pass."""

    suggested_weights: dict[str, float] = field(default_factory=dict)
    suggested_confidence_threshold: float = 0.30
    suggested_salience_threshold: float = 0.25

    weight_deltas: dict[str, float] = field(default_factory=dict)
    calibration_samples: int = 0
    quality_score: float = 0.0  # 0=uncalibrated, 1=perfectly calibrated
    notes: list[str] = field(default_factory=list)

    def apply(self, config: AntahkaranaConfig) -> AntahkaranaConfig:
        """Return a NEW AntahkaranaConfig with the tuned parameters applied."""
        import copy

        new = copy.deepcopy(config)
        if self.suggested_weights:
            new.salience_weights = self.suggested_weights
        if abs(self.suggested_confidence_threshold - config.confidence_threshold) > 0.01:
            new.confidence_threshold = self.suggested_confidence_threshold
        if abs(self.suggested_salience_threshold - config.salience_threshold) > 0.01:
            new.salience_threshold = self.suggested_salience_threshold
        return new

    def to_dict(self) -> dict[str, Any]:
        return {
            "suggested_weights": self.suggested_weights,
            "suggested_confidence_threshold": self.suggested_confidence_threshold,
            "suggested_salience_threshold": self.suggested_salience_threshold,
            "weight_deltas": self.weight_deltas,
            "calibration_samples": self.calibration_samples,
            "quality_score": round(self.quality_score, 4),
            "notes": self.notes,
        }


# ── Engine ────────────────────────────────────────────────────────────────────


class AutoTuneEngine:
    """Self-calibrating engine that reads outcome data and tunes AntahkaranaConfig.

    All tuning steps are additive (blended with ``learning_rate``) so the
    system drifts slowly toward the optimal configuration rather than
    jumping discontinuously.
    """

    def __init__(
        self,
        config: AntahkaranaConfig,
        *,
        learning_rate: float = _LEARNING_RATE,
    ) -> None:
        self._config = config
        self._lr = max(0.0, min(1.0, learning_rate))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def calibrate(
        self,
        db_path: str,
        *,
        karma_ledger: Any | None = None,
        decision_store: Any | None = None,
        sample_size: int = 200,
        use_calibration_tracker: bool = True,
    ) -> TuneReport:
        """Run one calibration pass and return a TuneReport.

        Parameters
        ----------
        db_path:
            Path to antahkarana.db (for manas_salience_log).
        karma_ledger:
            KarmaLedger instance for regret/success statistics.
        decision_store:
            RuntimeDecisionStore for decision quality statistics.
        sample_size:
            Max salience log rows to analyse.
        """
        report = TuneReport(
            suggested_weights=dict(self._config.salience_weights),
            suggested_confidence_threshold=self._config.confidence_threshold,
            suggested_salience_threshold=self._config.salience_threshold,
        )

        # ── Step 1: Tune salience weights from manas_salience_log ────────
        self._tune_salience_weights(db_path, report, sample_size=sample_size)

        # ── Step 2: Tune confidence threshold from Karma regret stats ────
        self._tune_confidence_threshold(report, karma_ledger=karma_ledger)

        # ── Step 3: Tune salience threshold from acceptance rate ─────────
        self._tune_salience_threshold(db_path, report, sample_size=sample_size)

        # ── Step 4: Refine confidence threshold from calibration ECE ─────
        if use_calibration_tracker:
            self._tune_from_calibration_tracker(db_path, report)

        # ── Step 5: Compute quality score ────────────────────────────────
        report.quality_score = self._compute_quality_score(report)

        log.info(
            "autotune: calibrated on %d samples, quality=%.3f conf_thresh=%.3f sal_thresh=%.3f",
            report.calibration_samples,
            report.quality_score,
            report.suggested_confidence_threshold,
            report.suggested_salience_threshold,
        )
        return report

    # ------------------------------------------------------------------
    # Tuning steps
    # ------------------------------------------------------------------

    def _tune_salience_weights(
        self,
        db_path: str,
        report: TuneReport,
        *,
        sample_size: int = 200,
    ) -> None:
        """Correlate each salience signal with accepted outcomes → tune weights."""
        try:
            rows = self._fetch_salience_logs(db_path, limit=sample_size)
        except Exception as exc:
            report.notes.append(f"salience_log unavailable: {exc}")
            return

        if len(rows) < _MIN_SAMPLES:
            report.notes.append(
                f"insufficient salience log rows ({len(rows)}<{_MIN_SAMPLES}); skipped weight tuning"  # noqa: E501
            )
            return

        report.calibration_samples = len(rows)

        # For each signal, compute mean(signal | accepted) - mean(signal | others)
        # Positive delta → signal predicts acceptance → should have higher weight
        accepted_signals: dict[str, list[float]] = {k: [] for k in _WEIGHT_KEYS}
        other_signals: dict[str, list[float]] = {k: [] for k in _WEIGHT_KEYS}

        for row in rows:
            scores = row["scores"]
            is_accepted = row["outcome"] == "accepted"
            bucket = accepted_signals if is_accepted else other_signals
            for k in _WEIGHT_KEYS:
                v = scores.get(k)
                if isinstance(v, (int, float)) and not math.isnan(v):
                    bucket[k].append(float(v))

        # Compute discriminative power per signal
        discriminative: dict[str, float] = {}
        for k in _WEIGHT_KEYS:
            a_vals = accepted_signals[k]
            o_vals = other_signals[k]
            if not a_vals:
                discriminative[k] = 0.0
                continue
            mean_a = sum(a_vals) / len(a_vals)
            mean_o = sum(o_vals) / len(o_vals) if o_vals else 0.0
            # Discriminative power: how much higher the signal is in accepted outcomes
            discriminative[k] = max(0.0, mean_a - mean_o)

        total_disc = sum(discriminative.values())
        if total_disc < 1e-6:
            report.notes.append("all signals have zero discriminative power; skipped weight tuning")
            return

        # Normalise → ideal_weights
        ideal_weights = {k: v / total_disc for k, v in discriminative.items()}

        # Blend: new = old*(1-lr) + ideal*lr
        current = self._config.salience_weights
        blended: dict[str, float] = {}
        deltas: dict[str, float] = {}
        for k in _WEIGHT_KEYS:
            old_w = current.get(k, 1.0 / len(_WEIGHT_KEYS))
            new_w = old_w * (1.0 - self._lr) + ideal_weights.get(k, old_w) * self._lr
            blended[k] = round(max(0.02, min(0.60, new_w)), 4)
            deltas[k] = round(new_w - old_w, 4)

        # Re-normalise blended weights to sum to 1.0
        total_b = sum(blended.values())
        blended = {k: round(v / total_b, 4) for k, v in blended.items()}

        report.suggested_weights = blended
        report.weight_deltas = deltas
        report.notes.append(
            f"weights tuned from {len(rows)} salience log rows; "
            f"top signal: {max(discriminative, key=discriminative.get)}"
        )

    def _tune_confidence_threshold(
        self,
        report: TuneReport,
        *,
        karma_ledger: Any | None = None,
    ) -> None:
        """Set threshold to midpoint between regret and success confidence distributions."""
        if karma_ledger is None:
            return

        try:
            regrets = karma_ledger.get_regrets()
        except Exception as exc:
            report.notes.append(f"karma_ledger read failed: {exc}")
            return

        # All non-regret karma entries that have a confidence value
        try:
            all_entries = karma_ledger.get_lessons() or []
        except Exception:
            all_entries = []

        regret_confs = [
            getattr(r, "confidence", None)
            for r in regrets
            if getattr(r, "confidence", None) is not None
        ]
        ok_confs = [
            getattr(r, "confidence", None)
            for r in all_entries
            if getattr(r, "confidence", None) is not None and not getattr(r, "regret", False)
        ]

        if len(regret_confs) < 3 or len(ok_confs) < 3:
            return

        mean_regret = sum(regret_confs) / len(regret_confs)
        mean_ok = sum(ok_confs) / len(ok_confs)

        if mean_ok <= mean_regret:
            report.notes.append("confidence: ok_conf <= regret_conf (unusual); threshold unchanged")
            return

        # Ideal threshold: midpoint between the two distributions
        ideal = (mean_regret + mean_ok) / 2.0
        current = self._config.confidence_threshold
        blended = current * (1.0 - self._lr) + ideal * self._lr
        report.suggested_confidence_threshold = round(max(0.10, min(0.70, blended)), 3)
        report.notes.append(
            f"confidence threshold: {current:.3f} → {report.suggested_confidence_threshold:.3f} "
            f"(mean_regret={mean_regret:.3f}, mean_ok={mean_ok:.3f})"
        )

    def _tune_salience_threshold(
        self,
        db_path: str,
        report: TuneReport,
        *,
        sample_size: int = 200,
    ) -> None:
        """Lower threshold if too many genuinely-useful impulses are deferred."""
        try:
            rows = self._fetch_salience_logs(db_path, limit=sample_size)
        except Exception:
            return

        if len(rows) < _MIN_SAMPLES:
            return

        accepted = sum(1 for r in rows if r["outcome"] == "accepted")
        deferred = sum(1 for r in rows if r["outcome"] == "deferred")
        total = len(rows)

        defer_rate = deferred / total
        accept_rate = accepted / total

        # If >70% of impulses are being deferred, threshold may be too aggressive
        current = self._config.salience_threshold
        if defer_rate > 0.70:
            ideal = current * 0.90  # nudge down
            report.suggested_salience_threshold = round(
                current * (1.0 - self._lr) + ideal * self._lr,
                3,
            )
            report.notes.append(
                f"salience threshold lowered: defer_rate={defer_rate:.1%} (too restrictive)"
            )
        elif accept_rate > 0.90:
            ideal = current * 1.10  # nudge up
            report.suggested_salience_threshold = round(
                max(0.05, min(0.75, current * (1.0 - self._lr) + ideal * self._lr)),
                3,
            )
            report.notes.append(
                f"salience threshold raised: accept_rate={accept_rate:.1%} (too permissive)"
            )

    # ------------------------------------------------------------------
    # Quality score
    # ------------------------------------------------------------------

    def _compute_quality_score(self, report: TuneReport) -> float:
        """Estimate calibration quality 0-1 from the magnitude of needed changes."""
        if not report.weight_deltas:
            return 0.5  # neutral — no data to judge

        # Smaller deltas = already well-calibrated
        max_delta = (
            max(abs(v) for v in report.weight_deltas.values()) if report.weight_deltas else 0.0
        )
        conf_delta = abs(report.suggested_confidence_threshold - self._config.confidence_threshold)
        sal_delta = abs(report.suggested_salience_threshold - self._config.salience_threshold)

        # Quality: 1 - normalised_change (high change = poor calibration)
        change = (max_delta + conf_delta + sal_delta) / 3.0
        return round(max(0.0, min(1.0, 1.0 - change * 2.0)), 4)

    def _tune_from_calibration_tracker(
        self,
        db_path: str,
        report: TuneReport,
    ) -> None:
        """Refine confidence threshold using CalibrationTracker's suggested_threshold."""
        try:
            from brain.antahkarana.buddhi.calibration_tracker import CalibrationTracker

            tracker = CalibrationTracker(db_path)
            cal_report = tracker.calibration_report()

            if cal_report.suggested_threshold is not None and cal_report.record_count >= 10:
                ideal = cal_report.suggested_threshold
                current = report.suggested_confidence_threshold
                blended = current * (1.0 - self._lr) + ideal * self._lr
                report.suggested_confidence_threshold = round(max(0.10, min(0.70, blended)), 3)
                report.notes.append(
                    f"calibration ECE={cal_report.ece:.3f} → "
                    f"confidence threshold refined to {report.suggested_confidence_threshold}"
                )
        except Exception as exc:
            log.debug("calibration tracker tuning failed: %s", exc)

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------

    def _fetch_salience_logs(self, db_path: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """Read recent rows from manas_salience_log."""
        with get_connection(db_path) as conn:
            rows = conn.execute(
                "SELECT scores_json, final_score, outcome "
                "FROM manas_salience_log "
                "ORDER BY rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()

        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                scores = json.loads(row[0] or "{}")
            except Exception:
                scores = {}
            result.append(
                {
                    "scores": scores,
                    "final_score": float(row[1] or 0.0),
                    "outcome": str(row[2] or ""),
                }
            )
        return result
