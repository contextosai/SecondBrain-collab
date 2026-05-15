"""Quality control plane public surface."""

from .coverage import QUALITY_COVERAGE_MATRIX, coverage_rows
from .gates import CompositeQualityGateEvaluator
from .harness import HarnessQualityService
from .harness_models import (
    REVIEW_ROLES,
    HarnessAnalysisEntry,
    HarnessAuditReport,
    HarnessCandidate,
    HarnessFileRecord,
    HarnessFinding,
    HarnessGcProposal,
    HarnessGcReport,
    HarnessPipelineRun,
)
from .harness_pipeline import HarnessPipelineService
from .models import (
    QualityCoverageRow,
    QualityDimensions,
    QualityGateDecision,
    QualityImprovementIssue,
    QualityReplayCase,
    QualityRunRef,
    QualityRunSummary,
    QualitySignal,
    QualitySuiteSummary,
)
from .service import QualityService

__all__ = [
    "QUALITY_COVERAGE_MATRIX",
    "CompositeQualityGateEvaluator",
    "HarnessAnalysisEntry",
    "HarnessAuditReport",
    "HarnessCandidate",
    "HarnessFileRecord",
    "HarnessFinding",
    "HarnessGcProposal",
    "HarnessGcReport",
    "HarnessPipelineRun",
    "HarnessPipelineService",
    "HarnessQualityService",
    "QualityCoverageRow",
    "QualityDimensions",
    "QualityGateDecision",
    "QualityImprovementIssue",
    "QualityReplayCase",
    "QualityRunRef",
    "QualityRunSummary",
    "QualityService",
    "QualitySignal",
    "QualitySuiteSummary",
    "REVIEW_ROLES",
    "coverage_rows",
]
