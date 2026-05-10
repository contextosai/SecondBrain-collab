"""AutoData — agentic self-instruct for high-quality grounded QA generation.

Implements Meta AI's AutoData / Agentic Self-Instruct framework against the
SecondBrain provider, kernel, and event-log primitives. See
``docs/autodata.md`` for the full design and citation.

Public surface:

    from brain.autodata import AutoDataLoop, AutoDataConfig, MetaOptimizer

    loop = AutoDataLoop.from_settings()
    result = loop.generate_for_source(source_text, source_id="paper-01")

The four sub-agents (Challenger, Quality Verifier, Weak Solver, Strong Solver,
Judge) are exposed through :mod:`brain.autodata.agents`; orchestration through
:mod:`brain.autodata.loop`; meta-optimization through :mod:`brain.autodata.meta`.
"""

from __future__ import annotations

from .contracts import (
    AcceptanceCriteria,
    AutoDataConfig,
    AutoDataResult,
    QAItem,
    RoundRecord,
    Rubric,
    RubricCriterion,
    SolverScores,
)
from .judge import JudgeResult, score_solver_outputs
from .karma_feed import make_karma_feed, record_round
from .loop import AutoDataLoop
from .meta import HarnessVariant, MetaOptimizer
from .tuning import (
    apply_autodata_tuning,
    coerce_autodata_tuning,
    config_to_autodata_tuning,
    load_autodata_tuning,
    render_challenger_prompt,
)

__all__ = [
    "AcceptanceCriteria",
    "AutoDataConfig",
    "AutoDataLoop",
    "AutoDataResult",
    "HarnessVariant",
    "JudgeResult",
    "MetaOptimizer",
    "QAItem",
    "RoundRecord",
    "Rubric",
    "RubricCriterion",
    "SolverScores",
    "apply_autodata_tuning",
    "coerce_autodata_tuning",
    "config_to_autodata_tuning",
    "load_autodata_tuning",
    "make_karma_feed",
    "record_round",
    "render_challenger_prompt",
    "score_solver_outputs",
]
