"""Cross-lane meta evaluation summaries and meta-learning from run history.

``build_meta_report`` — existing cross-lane summary (unchanged).
``MetaLearner`` — new: extracts which mutation strategies correlate with
  promotions, stores learned priors as Chitta procedural memories, and
  recommends the best strategy for each lane.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from brain.autotune.store import AutotuneStore

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# StrategyPrior — learned promotion rate per (lane, mutation_strategy)
# ---------------------------------------------------------------------------


@dataclass
class StrategyPrior:
    lane: str
    mutation_strategy: str
    attempt_count: int
    promotion_count: int  # "kept" + "promoted" runs
    promotion_rate: float  # promotion_count / attempt_count
    avg_gain: float
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


# ---------------------------------------------------------------------------
# MetaLearner
# ---------------------------------------------------------------------------


class MetaLearner:
    """Learn which mutation strategies work best, per lane, from run history."""

    def __init__(self, store: AutotuneStore) -> None:
        self._store = store

    # ------------------------------------------------------------------
    # Extraction
    # ------------------------------------------------------------------

    def extract_strategy_priors(self) -> dict[str, list[StrategyPrior]]:
        """Return per-lane list of StrategyPrior sorted by promotion_rate desc."""
        runs = self._store.list_runs(limit=500)

        # Accumulate counts per (lane, strategy)
        counts: dict[tuple[str, str], dict[str, Any]] = defaultdict(
            lambda: {"attempts": 0, "promotions": 0, "gains": []}
        )
        for run in runs:
            strategy = str(run.metadata.get("mutation_strategy", "unknown"))
            key = (run.lane, strategy)
            counts[key]["attempts"] += 1
            if run.status in {"kept", "promoted"}:
                counts[key]["promotions"] += 1
            if run.effective_primary_gain is not None:
                counts[key]["gains"].append(float(run.effective_primary_gain))

        by_lane: dict[str, list[StrategyPrior]] = defaultdict(list)
        for (lane, strategy), c in counts.items():
            attempts = c["attempts"]
            if attempts == 0:
                continue
            promotions = c["promotions"]
            avg_gain = sum(c["gains"]) / len(c["gains"]) if c["gains"] else 0.0
            prior = StrategyPrior(
                lane=lane,
                mutation_strategy=strategy,
                attempt_count=attempts,
                promotion_count=promotions,
                promotion_rate=round(promotions / attempts, 4),
                avg_gain=round(avg_gain, 6),
            )
            by_lane[lane].append(prior)

        # Sort each lane's priors by promotion_rate descending
        for lane in by_lane:
            by_lane[lane].sort(key=lambda p: (p.promotion_rate, p.avg_gain), reverse=True)

        return dict(by_lane)

    def best_strategy_for(self, lane: str) -> str | None:
        """Return the mutation strategy with the highest promotion rate for a lane.

        Returns None if there is no history for the lane yet.
        """
        priors = self.extract_strategy_priors()
        lane_priors = priors.get(lane, [])
        if not lane_priors:
            return None
        return lane_priors[0].mutation_strategy

    def winning_patterns(self) -> list[dict[str, Any]]:
        """Return human-readable summary of top strategies across all lanes."""
        priors = self.extract_strategy_priors()
        result = []
        for lane, plist in sorted(priors.items()):
            for p in plist[:3]:  # top-3 per lane
                result.append(
                    {
                        "lane": p.lane,
                        "strategy": p.mutation_strategy,
                        "attempts": p.attempt_count,
                        "promotions": p.promotion_count,
                        "promotion_rate": p.promotion_rate,
                        "avg_gain": p.avg_gain,
                    }
                )
        return result

    # ------------------------------------------------------------------
    # Chitta integration — store learned priors as procedural memory
    # ------------------------------------------------------------------

    def store_as_chitta_memory(self, antahkarana_stack: Any) -> int:
        """Persist the top strategy prior per lane as a Chitta procedural memory.

        Returns the number of memories written.
        """
        from brain.antahkarana.contracts import Impulse, LayerID

        priors = self.extract_strategy_priors()
        written = 0
        for lane, plist in priors.items():
            if not plist:
                continue
            best = plist[0]
            if best.attempt_count < 3:
                continue  # too few samples
            content = (
                f"Lane '{lane}': best mutation strategy is '{best.mutation_strategy}' "
                f"(promotion_rate={best.promotion_rate:.0%}, "
                f"avg_gain={best.avg_gain:.4f}, "
                f"n={best.attempt_count})"
            )
            impulse = Impulse(
                source=LayerID.ATMAN,
                target=LayerID.CHITTA,
                kind="consolidate",
                trace_id=f"meta_learner_{lane}",
                payload={
                    "store_type": "procedural",
                    "content": content,
                    "importance": min(0.9, 0.4 + best.promotion_rate * 0.5),
                    "metadata": {
                        "source": "meta_learner",
                        "lane": lane,
                        "strategy": best.mutation_strategy,
                        "promotion_rate": best.promotion_rate,
                        "avg_gain": best.avg_gain,
                    },
                },
            )
            try:
                antahkarana_stack.send(impulse)
                written += 1
                log.debug("meta_learner: stored procedural memory for lane %s", lane)
            except Exception as exc:
                log.warning("meta_learner: failed to write chitta memory for %s: %s", lane, exc)
        return written


def build_meta_report(*, store: AutotuneStore) -> dict[str, object]:
    runs = store.list_runs(limit=500)
    by_lane: dict[str, list[float]] = defaultdict(list)
    failures: dict[str, int] = defaultdict(int)
    strategies: dict[str, int] = defaultdict(int)
    confirmations: dict[str, dict[str, int]] = defaultdict(lambda: {"required": 0, "failed": 0})
    promotion_states: dict[str, int] = defaultdict(int)
    for run in runs:
        if run.effective_primary_gain is not None:
            by_lane[run.lane].append(float(run.effective_primary_gain))
        if run.status in {"failed", "timeout"}:
            failures[run.lane] += 1
        if run.confirmation_result and run.confirmation_result.triggered:
            confirmations[run.lane]["required"] += 1
            if run.confirmation_result.status == "failed":
                confirmations[run.lane]["failed"] += 1
        strategy = str(run.metadata.get("mutation_strategy", "unknown"))
        strategies[strategy] += 1
    for promotion in store.list_promotion_bundles(limit=200):
        promotion_states[promotion.review_state] += 1
    return {
        "lane_improvement": {
            lane: round(sum(values) / len(values), 6)
            for lane, values in sorted(by_lane.items())
            if values
        },
        "lane_failures": dict(sorted(failures.items())),
        "mutation_strategy_frequency": dict(sorted(strategies.items())),
        "lane_confirmation": dict(sorted(confirmations.items())),
        "benchmark_sources": {
            health.lane: store.benchmark_candidate_source_counts(health.lane)
            for health in store.list_lane_health()
        },
        "benchmark_origins": {
            health.lane: store.benchmark_candidate_origin_counts(health.lane)
            for health in store.list_lane_health()
        },
        "promotion_states": dict(sorted(promotion_states.items())),
    }
