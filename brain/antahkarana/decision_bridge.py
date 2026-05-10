"""Antahkarana → Decisioning bridge.

Translates cognitive outputs (CognitiveResult) into formal
RuntimeDecisionRecords and emits them into the governance audit trail.

Called **after** CognitiveLoop.process() returns — the loop stays pure.
Cross-DB correlation is via shared ``trace_id``.
"""

from __future__ import annotations

import logging
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impulse, Impression, LayerID
from brain.antahkarana.loop import CognitiveResult
from brain.decisions.record import DecisionStatus, RuntimeDecisionRecord
from brain.decisions.store import RuntimeDecisionStore

log = logging.getLogger(__name__)


class AntahkaranaDecisionBridge:
    """Emit RuntimeDecisionRecords from Antahkarana cognitive outputs.

    Each emitter is gated by a config flag so records are opt-in.
    """

    def __init__(
        self,
        store: RuntimeDecisionStore,
        config: AntahkaranaConfig | None = None,
    ) -> None:
        self._store = store
        self._config = config or AntahkaranaConfig()

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def emit_from_result(
        self,
        result: CognitiveResult,
        impulse: Impulse | None = None,
        *,
        event_log: Any | None = None,
    ) -> list[str]:
        """Inspect *result* impressions and emit decision records.

        Returns a list of emitted ``record_id`` strings.
        """
        if not self._config.decision_bridge_enabled:
            return []

        record_ids: list[str] = []
        impressions_by_layer = _index_impressions(result.impressions)
        trace_id = result.trace_id
        # Extract intent_ref from impulse payload when available
        intent_ref = ""
        if impulse is not None:
            payload = getattr(impulse, "payload", {}) or {}
            intent_ref = (
                payload.get("query", "")
                or payload.get("content", "")
                or payload.get("intent", "")
                or getattr(impulse, "kind", "")
            )

        if self._config.decision_bridge_emit_buddhi:
            rid = self._emit_buddhi(
                impressions_by_layer, trace_id, intent_ref=intent_ref, event_log=event_log
            )
            if rid:
                record_ids.append(rid)

        if self._config.decision_bridge_emit_viveka:
            rid = self._emit_viveka(
                impressions_by_layer, trace_id, intent_ref=intent_ref, event_log=event_log
            )
            if rid:
                record_ids.append(rid)

        if self._config.decision_bridge_emit_karma:
            rid = self._emit_karma(
                impressions_by_layer, trace_id, intent_ref=intent_ref, event_log=event_log
            )
            if rid:
                record_ids.append(rid)

        if self._config.decision_bridge_emit_completion:
            rid = self._emit_completion(
                result, trace_id, intent_ref=intent_ref, event_log=event_log
            )
            if rid:
                record_ids.append(rid)

        if record_ids:
            log.info(
                "antahkarana decision bridge emitted %d record(s) for trace %s",
                len(record_ids),
                trace_id,
            )

        return record_ids

    # ------------------------------------------------------------------
    # emitters
    # ------------------------------------------------------------------

    def _emit_buddhi(
        self,
        by_layer: dict[LayerID, list[Impression]],
        trace_id: str,
        *,
        intent_ref: str = "",
        event_log: Any | None = None,
    ) -> str | None:
        impressions = by_layer.get(LayerID.BUDDHI, [])
        if not impressions:
            return None
        # Use the last Buddhi impression (after oscillation settles)
        imp = impressions[-1]
        residue = imp.residue or {}

        plan = residue.get("plan", {})
        decision_memo = plan.get("decision_memo") if isinstance(plan, dict) else None
        strategy_val = plan.get("strategy") if isinstance(plan, dict) else None

        # Extract alternatives from reasoning if available
        alternatives: list[dict[str, Any]] = []
        reasoning = residue.get("reasoning")
        if isinstance(reasoning, dict) and "alternatives" in reasoning:
            raw_alts = reasoning["alternatives"]
            if isinstance(raw_alts, list):
                alternatives = [
                    {
                        "option": str(a.get("option", a) if isinstance(a, dict) else a),
                        "reason": str(a.get("reason", "") if isinstance(a, dict) else ""),
                    }
                    for a in raw_alts
                ]

        record = RuntimeDecisionRecord(
            decision_key="antahkarana.buddhi.judgment",
            status=DecisionStatus.DECIDED if imp.outcome == "accepted" else DecisionStatus.DEFERRED,
            confidence=imp.confidence,
            intent_ref=intent_ref,
            strategy=str(strategy_val or ""),
            alternatives_considered=alternatives,
            tags=["buddhi", "judgment"],
            output={
                "outcome": imp.outcome,
                "strategy": strategy_val,
                "decision_memo": decision_memo,
                "answer": residue.get("answer"),
            },
            rationale={
                "reasoning": residue.get("reasoning"),
                "sources": residue.get("sources"),
            },
            evidence_refs=residue.get("sources", [])
            if isinstance(residue.get("sources"), list)
            else [],
            lineage={"trace_id": trace_id, "layer": "buddhi"},
            metadata={"impression_id": imp.impression_id},
        )
        return self._store.emit(record, event_log=event_log)

    def _emit_viveka(
        self,
        by_layer: dict[LayerID, list[Impression]],
        trace_id: str,
        *,
        intent_ref: str = "",
        event_log: Any | None = None,
    ) -> str | None:
        impressions = by_layer.get(LayerID.VIVEKA, [])
        if not impressions:
            return None
        imp = impressions[-1]
        residue = imp.residue or {}

        approved = imp.outcome == "accepted"
        concerns = residue.get("concerns", [])

        record = RuntimeDecisionRecord(
            decision_key="antahkarana.viveka.gate",
            status=DecisionStatus.DECIDED if approved else DecisionStatus.REJECTED,
            confidence=1.0 if approved else 0.0,
            intent_ref=intent_ref,
            tags=["ethics", "gate", "viveka"],
            output={
                "approved": approved,
                "checks_passed": residue.get("checks_passed"),
                "concerns": concerns,
            },
            rationale={"gate_outcome": imp.outcome},
            lineage={"trace_id": trace_id, "layer": "viveka"},
            metadata={"impression_id": imp.impression_id},
        )
        return self._store.emit(record, event_log=event_log)

    def _emit_karma(
        self,
        by_layer: dict[LayerID, list[Impression]],
        trace_id: str,
        *,
        intent_ref: str = "",
        event_log: Any | None = None,
    ) -> str | None:
        impressions = by_layer.get(LayerID.KARMA, [])
        if not impressions:
            return None
        # First karma impression is the execute action
        imp = impressions[0]
        residue = imp.residue or {}

        # Extract regret_check from karma lessons if available
        regret_check = ""
        lessons = residue.get("lessons") or residue.get("karma_lessons")
        if isinstance(lessons, list) and lessons:
            regret_check = "; ".join(str(lesson) for lesson in lessons[:3])
        elif isinstance(lessons, str):
            regret_check = lessons

        record = RuntimeDecisionRecord(
            decision_key="antahkarana.karma.outcome",
            status=DecisionStatus.DECIDED,
            confidence=imp.confidence,
            intent_ref=intent_ref,
            tags=["karma", "action"],
            regret_check=regret_check,
            output={
                "outcome": imp.outcome,
                "action_id": residue.get("action_id"),
                "action_type": residue.get("action_type"),
            },
            lineage={"trace_id": trace_id, "layer": "karma"},
            metadata={"impression_id": imp.impression_id},
        )
        return self._store.emit(record, event_log=event_log)

    def _emit_completion(
        self,
        result: CognitiveResult,
        trace_id: str,
        *,
        intent_ref: str = "",
        event_log: Any | None = None,
    ) -> str | None:
        record = RuntimeDecisionRecord(
            decision_key="antahkarana.loop.completion",
            status=DecisionStatus.REJECTED if result.blocked else DecisionStatus.DECIDED,
            confidence=result.confidence,
            intent_ref=intent_ref,
            tags=["loop", "completion"],
            output={
                "answer": result.answer,
                "blocked": result.blocked,
                "block_reason": result.block_reason,
                "karma_id": result.karma_id,
                "impression_count": len(result.impressions),
            },
            rationale={"plan": result.plan} if result.plan else {},
            lineage={"trace_id": trace_id, "layer": "loop"},
        )
        return self._store.emit(record, event_log=event_log)


# ------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------


def _index_impressions(impressions: list[Impression]) -> dict[LayerID, list[Impression]]:
    """Group impressions by their layer."""
    by_layer: dict[LayerID, list[Impression]] = {}
    for imp in impressions:
        by_layer.setdefault(imp.layer, []).append(imp)
    return by_layer
