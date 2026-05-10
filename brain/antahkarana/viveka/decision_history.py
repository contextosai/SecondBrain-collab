"""VivekaCheck: Consult RuntimeDecisionStore for past decision patterns.

If similar actions have been consistently rejected or carry high-regret notes,
Viveka flags the current action.  Closes Gap #2 (decisions don't feed back to
Antahkarana) for the ethics gate.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from brain.antahkarana.viveka.models import VivekaCheck

if TYPE_CHECKING:
    from brain.decisions.store import RuntimeDecisionStore

log = logging.getLogger(__name__)

_REJECTION_THRESHOLD: float = 0.6  # >60% rejection rate → flag
_REGRET_THRESHOLD: float = 0.5  # >50% regret rate → flag
_MIN_SAMPLE: int = 3  # Need at least this many records to draw conclusions


class DecisionHistoryCheck:
    """Viveka check that consults RuntimeDecisionStore for past decision patterns.

    Queries decisions with matching ``action_type`` / ``strategy`` and flags
    when historical rejection or regret rates exceed configured thresholds.
    """

    def __init__(self, decision_store: "RuntimeDecisionStore") -> None:
        self._store = decision_store

    def check(self, payload: dict[str, Any]) -> VivekaCheck:
        """Return a VivekaCheck based on historical decision outcomes."""
        action_type = str(payload.get("action_type") or payload.get("decision") or "").strip()
        if not action_type:
            return VivekaCheck(name="decision_history", passed=True)

        try:
            # Query by strategy (action_type maps to stored strategy field)
            records = self._store.query(strategy=action_type, limit=30)
        except Exception as exc:
            log.debug("DecisionHistoryCheck query failed: %s", exc)
            return VivekaCheck(name="decision_history", passed=True)

        if len(records) < _MIN_SAMPLE:
            return VivekaCheck(name="decision_history", passed=True)

        # Rejection rate check
        rejected = sum(1 for r in records if str(r.get("status", "")).upper() in ("REJECTED",))
        rejection_rate = rejected / len(records)
        if rejection_rate >= _REJECTION_THRESHOLD:
            return VivekaCheck(
                name="decision_history",
                passed=False,
                concern=(
                    f"action '{action_type}' was rejected in "
                    f"{rejected}/{len(records)} past decisions "
                    f"({rejection_rate:.0%} rejection rate)"
                ),
            )

        # Regret rate check
        regret_records = [r for r in records if r.get("regret_check")]
        regret_rate = len(regret_records) / len(records)
        if regret_rate >= _REGRET_THRESHOLD and len(regret_records) >= _MIN_SAMPLE:
            return VivekaCheck(
                name="decision_history",
                passed=False,
                concern=(
                    f"high regret rate for '{action_type}': "
                    f"{len(regret_records)}/{len(records)} past decisions carry regret notes"
                ),
            )

        log.debug(
            "decision_history: action=%s records=%d rejected=%d regret=%d → pass",
            action_type,
            len(records),
            rejected,
            len(regret_records),
        )
        return VivekaCheck(name="decision_history", passed=True)
