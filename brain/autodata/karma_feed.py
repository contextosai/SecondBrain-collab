"""AutoData → Antahkarana karma bridge.

When AutoData runs a refinement round, this writes a corresponding
:class:`KarmaEntry` to the active Antahkarana karma ledger. Rejected rounds
are recorded as **regrets** with a lesson string — those flow through the
existing ``brain.autotune.karma_bridge`` machinery and surface as autotune
ideas on the ``autodata`` lane.

Wiring (one-direction; karma is best-effort):

    AutoDataLoop._feed_karma(action_type, payload)
        └─→ record_round(ledger, payload)
                └─→ KarmaLedger.record(KarmaEntry(action_type='autodata_round', ...))
                        └─→ (existing) propose_idea_from_karma → autotune lane=autodata

The ``autodata_round → autodata`` mapping is registered in
:data:`brain.autotune.karma_bridge.KARMA_ACTION_TO_LANE`.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:  # pragma: no cover
    from brain.antahkarana.karma.ledger import KarmaLedger

logger = logging.getLogger(__name__)


def record_round(
    ledger: "KarmaLedger",
    payload: dict[str, Any],
    *,
    trace_id: str = "",
) -> str | None:
    """Write one karma entry for an AutoData round. Returns action_id.

    ``payload`` is the dict the loop emits as ``autodata.round``: it carries
    ``source_id, round, weak_avg, strong_avg, gap, accepted, reasons``.
    """

    from brain.antahkarana.karma.models import KarmaEntry

    try:
        accepted = bool(payload.get("accepted"))
        weak_avg = float(payload.get("weak_avg") or 0.0)
        strong_avg = float(payload.get("strong_avg") or 0.0)
        gap = float(payload.get("gap") or 0.0)
        source_id = str(payload.get("source_id") or "")
        round_idx = int(payload.get("round") or 0)
        reasons = payload.get("reasons") or []
        if not isinstance(reasons, list):
            reasons = [str(reasons)]

        action_id = f"autodata_{uuid.uuid4().hex}"
        if accepted:
            outcome = "success"
            lesson = None
            input_summary = f"{source_id} round {round_idx}"
            output_summary = (
                f"accepted; weak={weak_avg:.2f}, strong={strong_avg:.2f}, gap={gap:.2f}"
            )
        else:
            outcome = "failure"
            lesson = "autodata gates failed: " + ("; ".join(str(r) for r in reasons) or "unknown")
            input_summary = f"{source_id} round {round_idx}"
            output_summary = (
                f"rejected; weak={weak_avg:.2f}, strong={strong_avg:.2f}, gap={gap:.2f}"
            )

        entry = KarmaEntry(
            action_id=action_id,
            action_type="autodata_round",
            input_summary=input_summary,
            output_summary=output_summary,
            outcome=outcome,
            confidence=max(0.0, min(1.0, gap if accepted else 0.5)),
            regret=not accepted,
            lesson=lesson,
            trace_id=trace_id or action_id,
        )
        ledger.record(entry)
        return action_id
    except Exception:  # noqa: BLE001 — never block sweep on karma write
        logger.debug("autodata.karma_feed: record_round failed", exc_info=True)
        return None


def make_karma_feed(
    ledger: "KarmaLedger", *, trace_id: str = ""
) -> Callable[[str, dict[str, Any]], None]:
    """Build a feed callable matching ``AutoDataLoop.karma_feed`` shape."""

    def _feed(action_type: str, payload: dict[str, Any]) -> None:
        if action_type != "autodata_round":
            return
        record_round(ledger, payload, trace_id=trace_id)

    return _feed


__all__ = ["make_karma_feed", "record_round"]
