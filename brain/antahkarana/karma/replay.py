"""Reward-Weighted Karma Replay — learn harder from worst mistakes.

Inspired by experience replay in reinforcement learning: high-regret karma
entries are sampled more often and re-injected into Chitta as semantic
memories, reinforcing the lesson so future Buddhi reasoning avoids the
same error.

The weight of a karma entry is:
  w = regret_severity × (1 / age_days^0.5)

High regret + recent = replayed most.  Old, low-regret entries fade out.

The replay creates a synthetic semantic memory in Chitta with content:
  "Lesson from past regret: {action_type} — {lesson}"

This gives Buddhi durable access to the top lessons without needing to
re-scan the entire KarmaLedger on every reasoning cycle.

Usage::

    replayer = KarmaReplay(config)
    result = replayer.run(karma_ledger, chitta_store, top_k=5)
    # result.replayed   — list of new Chitta memory IDs
    # result.skipped    — entries with no lesson text
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig

log = logging.getLogger(__name__)

_DEFAULT_TOP_K: int = 5
_MIN_LESSON_CHARS: int = 10


@dataclass
class ReplayResult:
    replayed: list[str] = field(default_factory=list)  # new Chitta memory IDs
    skipped: int = 0
    weights: list[float] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "replayed": self.replayed,
            "skipped": self.skipped,
            "weights": [round(w, 4) for w in self.weights],
            "notes": self.notes,
        }


class KarmaReplay:
    """Replay high-regret karma entries into Chitta as reinforced lessons."""

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        min_regret_weight: float = 0.05,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._min_weight = min_regret_weight

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(
        self,
        karma_ledger: Any,
        chitta_store: Any,
        *,
        top_k: int = _DEFAULT_TOP_K,
    ) -> ReplayResult:
        """Sample top-k regret entries by weight and replay into Chitta.

        Parameters
        ----------
        karma_ledger:
            KarmaLedger with ``get_regrets()`` method.
        chitta_store:
            ChittaStore with ``store()`` method.
        top_k:
            Maximum number of entries to replay per run.
        """
        result = ReplayResult()

        try:
            regrets = karma_ledger.get_regrets() or []
        except Exception as exc:
            result.notes.append(f"karma_ledger.get_regrets() failed: {exc}")
            return result

        if not regrets:
            result.notes.append("no regrets to replay")
            return result

        # Score each regret entry
        scored: list[tuple[float, Any]] = []
        for entry in regrets:
            lesson = str(getattr(entry, "lesson", "") or "").strip()
            if len(lesson) < _MIN_LESSON_CHARS:
                result.skipped += 1
                continue
            w = self._weight(entry)
            if w >= self._min_weight:
                scored.append((w, entry))

        # Sort by weight descending, take top_k
        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[:top_k]

        for weight, entry in top:
            memory_id = self._replay_entry(entry, weight, chitta_store)
            if memory_id:
                result.replayed.append(memory_id)
                result.weights.append(weight)
            else:
                result.skipped += 1

        result.notes.append(
            f"replayed {len(result.replayed)}/{len(regrets)} regrets "
            f"(top weight={result.weights[0]:.3f})"
            if result.weights
            else f"replayed {len(result.replayed)}/{len(regrets)} regrets"
        )
        log.info(
            "karma_replay: replayed=%d skipped=%d from %d regrets",
            len(result.replayed),
            result.skipped,
            len(regrets),
        )
        return result

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _replay_entry(
        self,
        entry: Any,
        weight: float,
        chitta_store: Any,
    ) -> str | None:
        """Store one replayed lesson as a semantic Chitta memory."""
        action_type = str(getattr(entry, "action_type", "unknown") or "unknown")
        lesson = str(getattr(entry, "lesson", "") or "").strip()
        confidence = float(getattr(entry, "confidence", 0.5) or 0.5)

        content = f"Lesson from past regret [{action_type}]: {lesson}"
        importance = min(1.0, weight * 2.0 + 0.3)  # high-regret → high-importance

        metadata = {
            "karma_replay": True,
            "action_type": action_type,
            "original_confidence": confidence,
            "replay_weight": round(weight, 4),
        }

        try:
            return chitta_store.store(
                content=content,
                store_type="semantic",
                importance=round(importance, 4),
                metadata=metadata,
            )
        except Exception as exc:
            log.debug("karma_replay store failed: %s", exc)
            return None

    @staticmethod
    def _weight(entry: Any) -> float:
        """Compute replay weight for a karma entry."""
        # Regret severity: marked regret entries have higher weight
        is_regret = bool(getattr(entry, "regret", False))
        confidence = float(getattr(entry, "confidence", 0.5) or 0.5)

        # Low confidence at time of regret → bigger lesson
        regret_severity = (1.0 - confidence) if is_regret else 0.3

        # Age discount: older entries are less relevant
        ts = getattr(entry, "created_at", None)
        age_days = 0.0
        if ts is not None:
            try:
                if isinstance(ts, str):
                    ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if isinstance(ts, datetime):
                    now = datetime.now(timezone.utc)
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    age_days = max(0.0, (now - ts).total_seconds() / 86400.0)
            except Exception:
                pass

        age_discount = 1.0 / math.sqrt(max(1.0, age_days))
        return round(regret_severity * age_discount, 4)
