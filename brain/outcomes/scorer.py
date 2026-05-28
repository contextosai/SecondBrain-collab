"""The leverage scoring model.

    Outcome Score = strategic_value + reusability + time_sensitivity
                  + evidence_strength + distribution_potential
                  - execution_effort - risk

The scorer keeps the *deterministic* parts of prioritisation in deterministic,
testable code (per the repo's behavior contract): time-sensitivity is a pure
function of days-to-deadline, evidence strength a pure function of how many
checkable refs back the item, and category baselines encode the standing bias
toward publishable assets, decisions, and closing real commitments.
"""

from __future__ import annotations

import os
from pathlib import Path

from brain.outcomes.schemas import Outcome, OutcomeCategory, ScoreComponents

# Standing baselines per category: (strategic_value, reusability,
# distribution_potential, execution_effort, risk). time_sensitivity and
# evidence_strength are computed per-item from real signals, not baked here.
_CATEGORY_BASELINE: dict[OutcomeCategory, tuple[float, float, float, float, float]] = {
    # A committed deliverable that already exists in draft: huge value, near
    # zero effort (it's written), low risk (you authored it).
    "follow_up": (4.5, 2.0, 1.0, 1.0, 1.0),
    "decision_memo": (4.0, 2.5, 0.5, 2.0, 1.5),
    "distribution": (3.0, 3.0, 5.0, 1.5, 1.0),
    "canonical_artifact": (4.0, 5.0, 3.0, 3.5, 1.0),
    "repo_improvement": (3.0, 4.0, 2.0, 3.0, 1.0),
    "meeting_brief": (3.5, 1.5, 0.5, 1.5, 0.5),
    "synthesis": (3.0, 4.0, 1.5, 3.0, 1.0),
    "diagnosis": (3.5, 3.0, 0.5, 2.5, 1.0),
}


def time_sensitivity_score(days_until_deadline: int | None) -> float:
    """Pure function: how urgent, on a 0–5 scale.

    Overdue work scores highest (the cost is already being paid every day);
    imminent work next; far-off or undated work lowest. This is what floats a
    blown deadline to the top of the board.
    """
    if days_until_deadline is None:
        return 0.5
    if days_until_deadline < 0:
        return 5.0  # already overdue — bleeding now
    if days_until_deadline <= 2:
        return 4.5
    if days_until_deadline <= 7:
        return 3.5
    if days_until_deadline <= 14:
        return 2.0
    if days_until_deadline <= 30:
        return 1.0
    return 0.5


def evidence_strength_score(n_refs: int, *, has_artifact: bool = False) -> float:
    """More checkable refs (and a ready artifact) ⇒ more trustworthy proposal."""
    base = min(3.0, 0.75 * max(0, n_refs))
    if has_artifact:
        base += 1.5
    return round(min(5.0, base), 3)


# ---------------------------------------------------------------------------
# Learned category weights — populated by ``sb outcome reflect --apply``.
# Read lazily with mtime-based cache invalidation so the launchd daily job
# picks up a freshly-saved weights file without a process restart.

_weights_cache: dict[str, float] | None = None
_weights_cache_mtime: float = 0.0


def _state_dir() -> Path:
    """Resolve the SecondBrain state directory without importing the world."""
    env_dir = os.environ.get("SB_STATE_DIR")
    if env_dir:
        return Path(env_dir)
    try:
        from brain.config import get_settings

        return Path(get_settings().paths.state_dir)
    except Exception:  # pragma: no cover - settings unavailable in some paths
        return Path.home() / ".secondbrain" / "state"


def get_category_weights() -> dict[str, float]:
    """Return current learned weights (cached, refreshed when file mtime changes)."""
    global _weights_cache, _weights_cache_mtime
    # Lazy import so scorer ↔ reflection stays a one-way dep.
    from brain.outcomes.reflection import load_weights, weights_path

    p = weights_path(_state_dir())
    try:
        mtime = p.stat().st_mtime if p.exists() else 0.0
    except OSError:
        mtime = 0.0
    if _weights_cache is None or mtime != _weights_cache_mtime:
        _weights_cache = load_weights(_state_dir())
        _weights_cache_mtime = mtime
    return _weights_cache


def baseline_components(category: OutcomeCategory) -> ScoreComponents:
    sv, reuse, dist, effort, risk = _CATEGORY_BASELINE.get(category, (3.0, 2.0, 1.0, 2.5, 1.0))
    # Apply the learned multiplier on strategic_value only — value is the lever
    # we want shipped/rejected feedback to move; effort/risk stay untouched.
    weight = get_category_weights().get(category, 1.0)
    return ScoreComponents(
        strategic_value=round(sv * weight, 3),
        reusability=reuse,
        distribution_potential=dist,
        execution_effort=effort,
        risk=risk,
    )


def rank(outcomes: list[Outcome]) -> list[Outcome]:
    """Highest leverage first; stable on title for deterministic output."""
    return sorted(outcomes, key=lambda o: (-o.score, o.title.lower()))
