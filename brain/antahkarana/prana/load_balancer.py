"""Cognitive Load Balancer — Prana-driven intelligent load shedding.

When cognitive load is high (many pending impulses, high processing latency,
energy depleted), this module ranks all pending impulses and proactively sheds
the lowest-value ones rather than waiting for timeouts or queue overflow.

This is quantifiably superhuman: humans under cognitive overload exhibit
attention tunneling (fixate on one thing, drop everything else indiscriminately).
SecondBrain sheds load *by utility* — highest-salience work is always preserved,
lowest is cleanly deferred with an audit trail.

Algorithm:
  1. Query PranaManager for pending impulse queue.
  2. Score each impulse by (priority × goal_alignment × novelty_penalty).
  3. Shed the bottom-N impulses (mark deferred in salience log).
  4. Return a LoadBalanceReport with what was shed, what was kept.

Usage::

    balancer = CognitiveLoadBalancer(config, prana_manager, goal_registry)
    report = balancer.run(db_path, current_queue_size=80)
    # report.shed_count, report.kept_count, report.shed_impulse_ids
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig

log = logging.getLogger(__name__)

_DEFAULT_LOAD_THRESHOLD: int = 30  # impulses before load-shedding kicks in
_DEFAULT_TARGET_UTILIZATION: float = 0.65  # target: keep this fraction of queue


@dataclass
class LoadBalanceReport:
    shed_count: int = 0
    kept_count: int = 0
    shed_impulse_ids: list[str] = field(default_factory=list)
    trigger_reason: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.shed_count + self.kept_count

    def to_dict(self) -> dict[str, Any]:
        return {
            "shed_count": self.shed_count,
            "kept_count": self.kept_count,
            "total": self.total,
            "shed_impulse_ids": self.shed_impulse_ids,
            "trigger_reason": self.trigger_reason,
            "notes": self.notes,
        }


class CognitiveLoadBalancer:
    """Intelligently shed low-value impulses when Prana signals overload."""

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        prana_manager: Any | None = None,
        goal_registry: Any | None = None,
        load_threshold: int | None = None,
        target_utilization: float = _DEFAULT_TARGET_UTILIZATION,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._prana = prana_manager
        self._goal_registry = goal_registry
        self._load_threshold = (
            load_threshold
            if load_threshold is not None
            else (self._config.overload_threshold if config else _DEFAULT_LOAD_THRESHOLD)
        )
        self._target_util = max(0.1, min(0.95, target_utilization))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(
        self,
        impulses: list[Any],
        *,
        force: bool = False,
    ) -> LoadBalanceReport:
        """Evaluate the impulse queue and shed if overloaded.

        Parameters
        ----------
        impulses:
            List of pending Impulse-like objects (need .impulse_id, .priority,
            .payload).
        force:
            If True, shed regardless of load threshold.
        """
        report = LoadBalanceReport()

        if not impulses:
            report.notes.append("empty queue; nothing to shed")
            return report

        queue_size = len(impulses)

        if not force and queue_size < self._load_threshold:
            report.kept_count = queue_size
            report.notes.append(
                f"queue_size={queue_size} below threshold={self._load_threshold}; no shedding"
            )
            return report

        report.trigger_reason = (
            f"queue_size={queue_size} ≥ threshold={self._load_threshold}"
            if not force
            else "forced_shed"
        )

        # Score and rank all impulses
        scored = self._score_all(impulses)
        scored.sort(key=lambda x: x[0], reverse=True)  # highest score first

        # Keep target_util fraction; shed the rest
        keep_count = max(1, int(queue_size * self._target_util))
        keep = scored[:keep_count]
        shed = scored[keep_count:]

        report.kept_count = len(keep)
        report.shed_count = len(shed)
        report.shed_impulse_ids = [str(getattr(imp, "impulse_id", "") or "") for _, imp in shed]

        report.notes.append(
            f"shed {len(shed)}/{queue_size} impulses (target_util={self._target_util:.0%}); "
            f"score range kept: [{keep[-1][0]:.3f}, {keep[0][0]:.3f}] "
            f"shed max: {shed[0][0]:.3f}"
            if shed
            else ""
        )

        log.info(
            "load_balancer: shed=%d kept=%d (queue was %d)",
            len(shed),
            len(keep),
            queue_size,
        )
        return report

    def is_overloaded(self, queue_size: int) -> bool:
        """True if queue_size exceeds overload threshold."""
        return queue_size >= self._load_threshold

    # ------------------------------------------------------------------
    # Scoring
    # ------------------------------------------------------------------

    def _score_all(self, impulses: list[Any]) -> list[tuple[float, Any]]:
        """Score all impulses; returns (score, impulse) pairs."""
        goal_terms = self._get_goal_terms()
        return [(self._score(imp, goal_terms), imp) for imp in impulses]

    def _score(self, impulse: Any, goal_terms: set[str]) -> float:
        """Compute retention score for one impulse. Higher = keep."""
        priority = float(getattr(impulse, "priority", 0.5) or 0.5)

        # Goal alignment bonus
        payload = getattr(impulse, "payload", {}) or {}
        content = str(payload.get("content") or payload.get("query") or "").lower()
        content_words = set(content.split())
        if goal_terms:
            goal_overlap = len(content_words & goal_terms) / max(len(goal_terms), 1)
        else:
            goal_overlap = 0.0

        # Urgency from payload
        urgency = float(payload.get("urgency", 0.5) or 0.5)

        # Combine: priority is primary, goal-alignment and urgency are secondary
        score = priority * 0.5 + goal_overlap * 0.3 + urgency * 0.2
        return round(min(1.0, max(0.0, score)), 4)

    def _get_goal_terms(self) -> set[str]:
        """Fetch keyword terms from active goals."""
        if self._goal_registry is None:
            return set()
        try:
            goals = self._goal_registry.active_goals() or []
        except Exception:
            return set()
        _STOP = {"the", "and", "for", "are", "was", "that", "this", "with"}
        terms: set[str] = set()
        for goal in goals[:5]:
            title = str(getattr(goal, "title", "") or "")
            for w in title.lower().split():
                if len(w) > 2 and w not in _STOP:
                    terms.add(w)
        return terms
