"""Decision catalog service for travel consideration layer."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import uuid
from typing import Any

from brain.decisions.record import RuntimeDecisionRecord
from brain.decisions.store import RuntimeDecisionStore
from brain.state.event_log import EventLog
from brain.db.topology import StateDatabase, resolve_db_path
from brain.travel.decision_catalog.schemas import DecisionCandidate, TravelDecisionRecord


class TravelDecisionCatalogService:
    """Decision recorder backed by runtime decision_records storage."""

    def __init__(self, db_path: Path, *, event_log: EventLog | None = None):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        self.event_log = event_log
        self.store = RuntimeDecisionStore(self.db_path)

    def record(
        self,
        record: TravelDecisionRecord,
        *,
        lineage_override: dict[str, Any] | None = None,
    ) -> TravelDecisionRecord:
        decision_key = self._decision_key_for_type(record.decision_type)
        lineage = {"service": "TravelDecisionCatalogService", "timestamp": record.timestamp}
        if lineage_override:
            lineage.update(lineage_override)
        runtime_record = RuntimeDecisionRecord(
            decision_key=decision_key,
            decision_version="1.0.0",
            status="DECIDED",
            subject_ids=[f"travel:intent:{record.intent_id}"],
            inputs_refs={"decision_id": record.decision_id, "decision_type": record.decision_type},
            output=record.to_dict(),
            confidence=0.82 if record.chosen else 0.5,
            rationale={"top_reasons": record.rationale},
            evidence_refs=[f"travel:decision:{record.decision_id}"],
            policy_result=dict(record.policy),
            budget_usage={},
            lineage=lineage,
            metadata={"intent_id": record.intent_id, "decision_type": record.decision_type},
        )
        self.store.emit(runtime_record, event_log=self.event_log)
        if self.event_log:
            self.event_log.log_event(
                event_type="travel_decision_recorded",
                actor="system",
                inputs={"decision_id": record.decision_id, "decision_type": record.decision_type},
                outputs={"intent_id": record.intent_id, "chosen": list(record.chosen)},
                status="completed",
                trace_id=f"travel:decision:{record.decision_id}",
                metadata={"source": "TravelDecisionCatalogService"},
            )
        return record

    def list(self, *, decision_type: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        decision_key = self._decision_key_for_type(decision_type) if decision_type else None
        rows = self.store.query(decision_key=decision_key, limit=max(1, int(limit)))
        extracted: list[dict[str, Any]] = []
        for row in rows:
            output = row.get("output")
            if isinstance(output, dict):
                if decision_type and str(output.get("decision_type", "")) != str(decision_type):
                    continue
                extracted.append(output)
        return extracted

    def rank_and_record(
        self,
        *,
        decision_type: str,
        intent_id: str,
        context_features: list[str],
        candidates: list[dict[str, Any]],
        constraints_applied: list[str] | None = None,
        experiment: dict[str, str] | None = None,
        top_k: int = 3,
        lineage_override: dict[str, Any] | None = None,
    ) -> TravelDecisionRecord:
        parsed: list[DecisionCandidate] = []
        for idx, item in enumerate(candidates):
            candidate_id = str(item.get("candidate_id", f"cand_{idx + 1}"))
            raw_score = item.get(
                "score", item.get("overall_score", item.get("adjusted_score", 0.0))
            )
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                score = 0.0
            parsed.append(
                DecisionCandidate(candidate_id=candidate_id, score=score, attrs=dict(item))
            )

        parsed.sort(key=lambda row: row.score, reverse=True)
        chosen = [item.candidate_id for item in parsed[: max(1, int(top_k))]]
        rationale: dict[str, list[str]] = {}
        for item in parsed[: max(1, int(top_k))]:
            notes: list[str] = []
            if item.attrs.get("price_total") is not None:
                notes.append(f"price_total={item.attrs.get('price_total')}")
            if item.attrs.get("total_cost") is not None:
                notes.append(f"total_cost={item.attrs.get('total_cost')}")
            if item.attrs.get("stops") is not None:
                notes.append(f"stops={item.attrs.get('stops')}")
            if not notes:
                notes.append("highest_ranked_by_score")
            rationale[item.candidate_id] = notes

        record = TravelDecisionRecord(
            decision_id=f"tdec_{uuid.uuid4().hex[:12]}",
            decision_type=decision_type,
            intent_id=intent_id,
            context_features=list(context_features),
            candidates=parsed,
            chosen=chosen,
            rationale=rationale,
            policy={"constraints_applied": list(constraints_applied or [])},
            experiment=dict(experiment or {}),
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        return self.record(record, lineage_override=lineage_override)

    def record_intent_classification(
        self,
        *,
        intent_id: str,
        selected_intent: str,
        candidate_scores: dict[str, float] | None = None,
    ) -> TravelDecisionRecord:
        candidates = [
            DecisionCandidate(candidate_id=key, score=float(val), attrs={})
            for key, val in (candidate_scores or {}).items()
        ]
        candidates.sort(key=lambda row: row.score, reverse=True)
        return self.record(
            TravelDecisionRecord(
                decision_id=f"tdec_{uuid.uuid4().hex[:12]}",
                decision_type="intent_classification",
                intent_id=intent_id,
                context_features=["intent_router_v1"],
                candidates=candidates,
                chosen=[selected_intent],
                rationale={
                    selected_intent: ["Highest intent score from keyword and slot signals."]
                },
                policy={},
                experiment={"name": "intent_router_v1", "bucket": "A"},
                timestamp=datetime.now(timezone.utc).isoformat(),
            )
        )

    def record_context_compilation(
        self,
        *,
        intent_id: str,
        context_confidence: float,
        context_features: list[str],
    ) -> TravelDecisionRecord:
        return self.record(
            TravelDecisionRecord(
                decision_id=f"tdec_{uuid.uuid4().hex[:12]}",
                decision_type="context_compilation",
                intent_id=intent_id,
                context_features=list(context_features),
                candidates=[],
                chosen=["compiled_context_pack"],
                rationale={
                    "compiled_context_pack": [f"context_confidence={context_confidence:.3f}"]
                },
                policy={"constraints_applied": []},
                experiment={"name": "context_compiler_v1", "bucket": "A"},
                timestamp=datetime.now(timezone.utc).isoformat(),
            )
        )

    def record_content_retrieval(
        self,
        *,
        intent_id: str,
        content_confidence: float,
        citation_count: int,
        entity_count: int,
        fact_count: int,
    ) -> TravelDecisionRecord:
        return self.record(
            TravelDecisionRecord(
                decision_id=f"tdec_{uuid.uuid4().hex[:12]}",
                decision_type="content_retrieval",
                intent_id=intent_id,
                context_features=[
                    f"content_confidence={content_confidence:.3f}",
                    f"citations={citation_count}",
                    f"entities={entity_count}",
                    f"facts={fact_count}",
                ],
                candidates=[],
                chosen=["content_bundle"],
                rationale={
                    "content_bundle": [
                        "Evidence bundle assembled from KG, policy hints, and constraints."
                    ]
                },
                policy={"constraints_applied": []},
                experiment={"name": "content_retrieval_v1", "bucket": "A"},
                timestamp=datetime.now(timezone.utc).isoformat(),
            )
        )

    def record_plan_composition(
        self,
        *,
        intent_id: str,
        plan_id: str,
        step_count: int,
        blocked_steps: int,
    ) -> TravelDecisionRecord:
        status = "blocked" if blocked_steps > 0 else "completed"
        return self.record(
            TravelDecisionRecord(
                decision_id=f"tdec_{uuid.uuid4().hex[:12]}",
                decision_type="plan_composition",
                intent_id=intent_id,
                context_features=[
                    f"plan_id={plan_id}",
                    f"step_count={step_count}",
                    f"status={status}",
                ],
                candidates=[],
                chosen=[status],
                rationale={
                    status: ["Composition plan evaluated with action gateway side-effect policy."]
                },
                policy={"constraints_applied": ["side_effect_policy"]},
                experiment={"name": "travel_orchestrator_v1", "bucket": "A"},
                timestamp=datetime.now(timezone.utc).isoformat(),
            )
        )

    @staticmethod
    def _decision_key_for_type(decision_type: str | None) -> str:
        token = str(decision_type or "").strip().lower()
        if "intent" in token:
            return "travel.intent.classification"
        if "context" in token:
            return "travel.context.compilation"
        if "content" in token:
            return "travel.content.retrieval"
        if "composition" in token or "plan" in token:
            return "travel.plan.composition"
        return "travel.ranking.selection"
