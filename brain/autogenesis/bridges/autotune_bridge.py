"""AutoTune ↔ SEPL bridge.

SecondBrain already has a mature self-calibrator in
``brain.antahkarana.autotune.AutoTuneEngine`` that reads Manas salience
logs + Karma regret and rewrites the ``AntahkaranaConfig`` salience
weights + thresholds. Under AGP, those config parameters are evolvable
**variables** belonging to a ``mem``-type RSPL resource, and AutoTune is
one concrete SEPL Improve operator.

This bridge:

1.  Registers the current ``AntahkaranaConfig`` as an RSPL resource named
    ``antahkarana_config`` (type = MEM, trainable = True) if it isn't
    already registered.
2.  Exposes an ``AutoTuneOptimizer`` that implements ``ImproveOp`` — it
    produces a :class:`Modification` with the new suggested weights and
    thresholds taken directly from ``AutoTuneEngine.calibrate``.
3.  Supplies an :class:`AutoTuneObjective` helper that converts
    ``TuneReport.quality_score`` into an :class:`Evaluation`, so Commit
    only writes back when calibration quality improved.

The engine's own tuning logic is unchanged. We only re-shape its output
so it plugs into the ρ/σ/ι/ε/κ operator algebra.
"""

from __future__ import annotations

import logging
from typing import Any

from ..rspl.entity import EntityType, ResourceEntity, ResourceRecord
from ..rspl.registry import ResourceRegistry
from ..sepl.operators import EvaluateOp, ImproveOp
from ..sepl.spaces import Evaluation, Hypothesis, Modification, Objective, Trace, VariableEdit
from ..sepl.variables import VariableSet

log = logging.getLogger(__name__)


ANTAHKARANA_RESOURCE_NAME = "antahkarana_config"
_RESOURCE_TYPE = EntityType.MEM


# ----------------------------------------------------------------------
# Resource seeding
# ----------------------------------------------------------------------


def ensure_antahkarana_resource(
    registry: ResourceRegistry,
    config: Any,
) -> ResourceRecord:
    """Make sure the AntahkaranaConfig is represented as an RSPL record.

    Returns the current latest record. Idempotent — safe to call every
    loop iteration.
    """
    mgr = registry.manager(_RESOURCE_TYPE)
    vm = registry.version_manager
    existing = vm.latest(_RESOURCE_TYPE, ANTAHKARANA_RESOURCE_NAME)
    if existing is not None:
        return existing
    record = ResourceRecord(
        entity=ResourceEntity(
            type=_RESOURCE_TYPE,
            name=ANTAHKARANA_RESOURCE_NAME,
            description="Antahkarana salience weights and thresholds — tuned by AutoTune",
            trainable=True,
            metadata={"source": "antahkarana.autotune"},
        ),
        version="v1.0.0",
        impl_descriptor="antahkarana:AntahkaranaConfig",
        init_params={},
        exported_schemas={
            "salience_weights": dict(getattr(config, "salience_weights", {}) or {}),
            "confidence_threshold": float(getattr(config, "confidence_threshold", 0.30)),
            "salience_threshold": float(getattr(config, "salience_threshold", 0.25)),
        },
    )
    return mgr.register(record)


# ----------------------------------------------------------------------
# Improve operator wrapping AutoTuneEngine
# ----------------------------------------------------------------------


class AutoTuneOptimizer(ImproveOp):
    """ImproveOp that calls AutoTuneEngine.calibrate().

    Produces a single :class:`VariableEdit` updating the
    ``antahkarana_config`` resource's schemas with the tuned weights and
    thresholds suggested by the engine.
    """

    name = "improve.autotune"

    def __init__(
        self,
        engine: Any,  # AutoTuneEngine — kept loose to avoid hard import
        *,
        db_path: str,
        karma_ledger: Any | None = None,
        decision_store: Any | None = None,
        sample_size: int = 200,
    ) -> None:
        self._engine = engine
        self._db_path = db_path
        self._karma = karma_ledger
        self._ds = decision_store
        self._sample_size = sample_size
        self._last_report: Any | None = None

    @property
    def last_report(self) -> Any | None:
        return self._last_report

    def __call__(
        self,
        selected: VariableSet,
        trace: Trace,
        hypothesis: Hypothesis,
    ) -> Modification:
        # Only operate on the antahkarana_config resource
        target = selected.find(_RESOURCE_TYPE, ANTAHKARANA_RESOURCE_NAME)
        if target is None:
            return Modification(edits=[], summary="autotune: antahkarana_config not in selection")

        try:
            report = self._engine.calibrate(
                self._db_path,
                karma_ledger=self._karma,
                decision_store=self._ds,
                sample_size=self._sample_size,
            )
        except Exception as exc:
            log.warning("autotune bridge: calibrate() failed: %s", exc)
            return Modification(edits=[], summary=f"autotune failed: {exc}")

        self._last_report = report

        new_payload = dict(target.payload)
        if report.suggested_weights:
            new_payload["salience_weights"] = dict(report.suggested_weights)
        new_payload["confidence_threshold"] = float(report.suggested_confidence_threshold)
        new_payload["salience_threshold"] = float(report.suggested_salience_threshold)

        edit = VariableEdit(
            type=_RESOURCE_TYPE,
            name=ANTAHKARANA_RESOURCE_NAME,
            payload=new_payload,
            rationale=(
                f"autotune quality={report.quality_score:.3f} samples={report.calibration_samples}"
            ),
        )
        return Modification(
            edits=[edit],
            summary=f"autotune calibration (quality={report.quality_score:.3f})",
        )


# ----------------------------------------------------------------------
# Evaluator pairing — score by TuneReport.quality_score
# ----------------------------------------------------------------------


class AutoTuneObjective(EvaluateOp):
    """Score candidate Antahkarana configs by calibration quality.

    Reads ``quality_score`` from the most recent :class:`AutoTuneOptimizer`
    run. Pair this evaluator with the same optimizer instance so scoring
    reflects the actual calibration pass.
    """

    name = "evaluate.autotune"

    def __init__(
        self,
        optimizer: AutoTuneOptimizer,
        *,
        accept_threshold: float = 0.6,
    ) -> None:
        self._optimizer = optimizer
        self._threshold = accept_threshold

    def __call__(
        self,
        candidate: VariableSet,
        objective: Objective,
        *,
        baseline: Evaluation | None = None,
    ) -> Evaluation:
        report = self._optimizer.last_report
        if report is None:
            # Baseline pre-run: use 0 so the post-run score has something to beat.
            return Evaluation(
                score=0.0,
                components={"quality_score": 0.0, "samples": 0.0},
                judgement="autotune: no report yet (baseline)",
                passed=False,
            )
        score = float(getattr(report, "quality_score", 0.0))
        samples = int(getattr(report, "calibration_samples", 0))
        return Evaluation(
            score=score,
            components={"quality_score": score, "samples": float(samples)},
            judgement=f"autotune report ({samples} samples)",
            passed=score >= self._threshold,
        )


__all__ = [
    "AutoTuneOptimizer",
    "AutoTuneObjective",
    "ensure_antahkarana_resource",
    "ANTAHKARANA_RESOURCE_NAME",
]
