"""Seed Buddhi strategy selection from past RuntimeDecisionRecords.

Queries historical decision alternatives to inform current reasoning —
closing Gap #3 (decisions don't feed back to Antahkarana) for the reasoning
layer.  The returned alternatives are injected into the Buddhi prompt so the
LLM can weight proven strategies more heavily.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.decisions.store import RuntimeDecisionStore

log = logging.getLogger(__name__)

_MAX_SEED_ALTERNATIVES: int = 8


def fetch_past_alternatives(
    query: str,
    decision_store: "RuntimeDecisionStore",
    *,
    max_records: int = 15,
    max_alternatives: int = _MAX_SEED_ALTERNATIVES,
) -> list[dict[str, Any]]:
    """Return past decision alternatives relevant to *query*.

    Queries RuntimeDecisionStore for:
    1. Buddhi judgment records (decision_key=antahkarana.buddhi.judgment)
    2. Any records whose intent_ref contains the query

    Returns a deduplicated list of alternative dicts, sorted by confidence
    (highest first), suitable for injection into the Buddhi prompt.
    """
    if not query.strip():
        return []

    try:
        buddhi_records = decision_store.query(
            decision_key="antahkarana.buddhi.judgment",
            limit=max_records,
        )
        # Intent-ref similarity (prefix match — store uses exact= match,
        # so we try the first 100 chars as a best-effort filter)
        intent_records: list[dict[str, Any]] = []
        short_intent = query[:100].strip()
        if short_intent:
            try:
                intent_records = decision_store.query(
                    intent_ref=short_intent, limit=max_records // 2
                )
            except Exception:
                pass
    except Exception as exc:
        log.debug("fetch_past_alternatives failed: %s", exc)
        return []

    seen_ids: set[str] = set()
    alternatives: list[dict[str, Any]] = []

    for record in buddhi_records + intent_records:
        rid = record.get("record_id", "")
        if rid in seen_ids:
            continue
        seen_ids.add(rid)

        raw_alts = record.get("alternatives_considered") or []
        if isinstance(raw_alts, str):
            try:
                raw_alts = json.loads(raw_alts)
            except Exception:
                raw_alts = []
        if not isinstance(raw_alts, list):
            continue

        confidence = float(record.get("confidence", 0.5))
        status = str(record.get("status", ""))

        for alt in raw_alts:
            if isinstance(alt, dict):
                alternatives.append(
                    {
                        **alt,
                        "_source": "decision_history",
                        "_confidence": confidence,
                        "_status": status,
                    }
                )

    # Deduplicate by option text, keep highest-confidence entry
    by_option: dict[str, dict[str, Any]] = {}
    for alt in alternatives:
        key = str(alt.get("option", "")).lower().strip()
        if not key:
            continue
        existing = by_option.get(key)
        if existing is None or alt["_confidence"] > existing["_confidence"]:
            by_option[key] = alt

    result = sorted(by_option.values(), key=lambda a: a["_confidence"], reverse=True)
    result = result[:max_alternatives]

    log.debug(
        "decision_seed: query=%r → %d unique past alternatives",
        query[:60],
        len(result),
    )
    return result
