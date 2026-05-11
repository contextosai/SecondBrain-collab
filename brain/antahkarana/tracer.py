"""Causal Chain Tracer — explains *why* a decision was made.

Walks the impulse→impression→decision graph stored in antahkarana.db and
RuntimeDecisionStore to produce a human-readable causal narrative.

SecondBrain can introspect its own reasoning chain — something humans find
extremely difficult:  "Given this impulse, here is every step that led to
the final decision, with confidence at each stage."

Usage::

    tracer = CausalChainTracer(db_path, decision_store=ds)

    chain = tracer.trace(impulse_id="abc-123")
    # chain.narrative   — plain-English explanation
    # chain.steps       — list[CausalStep] with layer, outcome, confidence
    # chain.root_cause  — single-line summary of the decisive factor

    # Or trace by decision key:
    chain = tracer.trace_decision(decision_key="antahkarana.buddhi.judgment",
                                  intent_ref="migrate architecture")
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.db import get_connection

log = logging.getLogger(__name__)

_MAX_STEPS = 20  # cap graph traversal depth


# ── Data models ───────────────────────────────────────────────────────────────


@dataclass
class CausalStep:
    layer: str
    outcome: str
    confidence: float
    residue_summary: str = ""
    timestamp: str = ""


@dataclass
class CausalChain:
    impulse_id: str
    steps: list[CausalStep] = field(default_factory=list)
    decision_records: list[dict[str, Any]] = field(default_factory=list)
    narrative: str = ""
    root_cause: str = ""
    total_confidence_drop: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "impulse_id": self.impulse_id,
            "steps": [
                {
                    "layer": s.layer,
                    "outcome": s.outcome,
                    "confidence": round(s.confidence, 4),
                    "residue_summary": s.residue_summary,
                    "timestamp": s.timestamp,
                }
                for s in self.steps
            ],
            "decision_records": self.decision_records,
            "narrative": self.narrative,
            "root_cause": self.root_cause,
            "total_confidence_drop": round(self.total_confidence_drop, 4),
        }


# ── Tracer ────────────────────────────────────────────────────────────────────


class CausalChainTracer:
    """Walk antahkarana.db impressions + RuntimeDecisionStore to build causal chain."""

    def __init__(
        self,
        db_path: str,
        *,
        decision_store: Any | None = None,
    ) -> None:
        self._db_path = db_path
        self._decision_store = decision_store

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def trace(self, impulse_id: str) -> CausalChain:
        """Trace all impressions for a given impulse_id.

        Fetches impressions from ``antahkarana_impressions`` ordered by
        creation time, then enriches with decision records if available.
        """
        chain = CausalChain(impulse_id=impulse_id)

        trace_id = self._trace_id_for_impulse(impulse_id)
        if trace_id:
            steps = self._fetch_trace_impression_steps(trace_id)
        else:
            steps = self._fetch_impression_steps(impulse_id)
            if not steps:
                # CLI and operator surfaces pass trace_id here. Treat the
                # input as a trace key when no direct impulse match exists.
                trace_steps = self._fetch_trace_impression_steps(impulse_id)
                if trace_steps:
                    trace_id = impulse_id
                    steps = trace_steps
        chain.steps = steps

        if self._decision_store is not None:
            chain.decision_records = self._fetch_decision_records(impulse_id, trace_id=trace_id)

        chain.total_confidence_drop = self._compute_confidence_drop(steps)
        chain.root_cause = self._identify_root_cause(steps, chain.decision_records)
        chain.narrative = self._build_narrative(chain)

        log.debug(
            "causal_trace: impulse=%s steps=%d decisions=%d root_cause=%r",
            impulse_id[:12],
            len(steps),
            len(chain.decision_records),
            chain.root_cause[:60] if chain.root_cause else "",
        )
        return chain

    def trace_decision(
        self,
        decision_key: str,
        *,
        intent_ref: str = "",
        limit: int = 5,
    ) -> list[CausalChain]:
        """Return causal chains for recent decisions matching ``decision_key``.

        Useful for auditing: "Why did Buddhi keep choosing 'search_more'?"
        """
        if self._decision_store is None:
            return []

        impulse_ids = self._impulse_ids_for_decision(
            decision_key, intent_ref=intent_ref, limit=limit
        )
        chains = []
        for iid in impulse_ids:
            chains.append(self.trace(iid))
        return chains

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------

    def _fetch_impression_steps(self, impulse_id: str) -> list[CausalStep]:
        """Read antahkarana_impressions for this impulse, ordered by time."""
        try:
            with get_connection(self._db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT layer, outcome, confidence, residue_json, created_at
                    FROM antahkarana_impressions
                    WHERE impulse_id = ?
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (impulse_id, _MAX_STEPS),
                ).fetchall()
        except Exception as exc:
            log.debug("tracer: impression fetch failed: %s", exc)
            return []

        steps: list[CausalStep] = []
        for row in rows:
            layer, outcome, confidence, residue_json, ts = row
            residue_summary = self._summarise_residue(residue_json or "{}")
            steps.append(
                CausalStep(
                    layer=str(layer or ""),
                    outcome=str(outcome or ""),
                    confidence=float(confidence or 0.0),
                    residue_summary=residue_summary,
                    timestamp=str(ts or ""),
                )
            )
        return steps

    def _fetch_trace_impression_steps(self, trace_id: str) -> list[CausalStep]:
        """Read all impressions for a trace, ordered by impulse then impression time."""
        if not trace_id:
            return []
        try:
            with get_connection(self._db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT im.layer, im.outcome, im.confidence, im.residue_json, im.created_at
                    FROM antahkarana_impulses i
                    JOIN antahkarana_impressions im ON im.impulse_id = i.id
                    WHERE i.trace_id = ?
                    ORDER BY i.created_at ASC, i.rowid ASC, im.created_at ASC, im.rowid ASC
                    LIMIT ?
                    """,
                    (trace_id, _MAX_STEPS),
                ).fetchall()
        except Exception as exc:
            log.debug("tracer: trace impression fetch failed: %s", exc)
            return []

        steps: list[CausalStep] = []
        for row in rows:
            layer, outcome, confidence, residue_json, ts = row
            residue_summary = self._summarise_residue(residue_json or "{}")
            steps.append(
                CausalStep(
                    layer=str(layer or ""),
                    outcome=str(outcome or ""),
                    confidence=float(confidence or 0.0),
                    residue_summary=residue_summary,
                    timestamp=str(ts or ""),
                )
            )
        return steps

    def _fetch_decision_records(
        self,
        impulse_id: str,
        *,
        trace_id: str = "",
    ) -> list[dict[str, Any]]:
        """Fetch RuntimeDecisionRecords linked to this impulse."""
        if self._decision_store is None:
            return []

        trace_id = trace_id or self._trace_id_for_impulse(impulse_id)
        records = self._recent_decision_records(limit=200, trace_id=trace_id)

        matched: list[dict[str, Any]] = []
        for rec in records:
            if self._record_matches_impulse(rec, impulse_id, trace_id):
                matched.append(self._decision_rec_to_dict(rec))
                if len(matched) >= 10:
                    break
        return matched

    def _impulse_ids_for_decision(
        self,
        decision_key: str,
        *,
        intent_ref: str,
        limit: int,
    ) -> list[str]:
        """Find impulse_ids associated with a decision key via decision_store."""
        if self._decision_store is None:
            return []
        records = self._recent_decision_records(decision_key=decision_key, limit=500)

        ids: list[str] = []
        for rec in records:
            if self._record_decision_key(rec) != decision_key:
                continue
            if intent_ref and intent_ref.lower() not in self._record_intent_ref(rec).lower():
                continue

            trace_id = self._record_trace_id(rec)
            candidates = self._impulse_ids_for_trace(trace_id) if trace_id else []
            if not candidates:
                legacy_ref = self._record_intent_ref(rec)
                candidates = [legacy_ref] if legacy_ref else []

            for impulse_id in candidates:
                if impulse_id and impulse_id not in ids:
                    ids.append(impulse_id)
                    if len(ids) >= limit:
                        return ids
        return ids

    def _recent_decision_records(
        self,
        *,
        decision_key: str | None = None,
        trace_id: str | None = None,
        limit: int,
    ) -> list[Any]:
        """Fetch recent decision records across current and legacy store APIs."""
        if self._decision_store is None:
            return []

        query = getattr(self._decision_store, "query", None)
        if callable(query):
            try:
                kwargs: dict[str, Any] = {"limit": limit}
                if decision_key:
                    kwargs["decision_key"] = decision_key
                if trace_id:
                    # RuntimeDecisionStore.query uses run_id as a lineage-json
                    # substring filter, which also works for trace_id values.
                    kwargs["run_id"] = trace_id
                records = list(query(**kwargs) or [])
                if records:
                    return records
            except Exception:
                log.debug("tracer: decision query failed", exc_info=True)

        list_recent = getattr(self._decision_store, "list_recent", None)
        if callable(list_recent):
            try:
                return list(list_recent(limit=limit) or [])
            except Exception:
                log.debug("tracer: decision list_recent failed", exc_info=True)

        return []

    def _trace_id_for_impulse(self, impulse_id: str) -> str:
        """Return the trace_id for an impulse, or an empty string if unavailable."""
        try:
            with get_connection(self._db_path) as conn:
                row = conn.execute(
                    "SELECT trace_id FROM antahkarana_impulses WHERE id = ? LIMIT 1",
                    (impulse_id,),
                ).fetchone()
        except Exception:
            return ""
        if row is None:
            return ""
        try:
            return str(row["trace_id"] or "")
        except Exception:
            return str(row[0] or "")

    def _impulse_ids_for_trace(self, trace_id: str) -> list[str]:
        """Return impulse IDs for a trace, ordered by creation time."""
        if not trace_id:
            return []
        try:
            with get_connection(self._db_path) as conn:
                rows = conn.execute(
                    """
                    SELECT id FROM antahkarana_impulses
                    WHERE trace_id = ?
                    ORDER BY created_at ASC, rowid ASC
                    LIMIT ?
                    """,
                    (trace_id, _MAX_STEPS),
                ).fetchall()
        except Exception:
            return []
        ids: list[str] = []
        for row in rows:
            try:
                ids.append(str(row["id"] or ""))
            except Exception:
                ids.append(str(row[0] or ""))
        return [item for item in ids if item]

    def _record_matches_impulse(self, rec: Any, impulse_id: str, trace_id: str) -> bool:
        """Return True when a decision record is linked to this impulse or trace."""
        record_trace = self._record_trace_id(rec)
        if trace_id and record_trace == trace_id:
            return True
        iref = self._record_intent_ref(rec)
        return bool(iref and (impulse_id in iref or iref in impulse_id))

    @staticmethod
    def _record_value(rec: Any, key: str, default: Any = "") -> Any:
        if isinstance(rec, dict):
            return rec.get(key, default)
        return getattr(rec, key, default)

    @classmethod
    def _record_lineage(cls, rec: Any) -> dict[str, Any]:
        lineage = cls._record_value(rec, "lineage", {})
        return lineage if isinstance(lineage, dict) else {}

    @classmethod
    def _record_trace_id(cls, rec: Any) -> str:
        return str(cls._record_lineage(rec).get("trace_id") or "")

    @classmethod
    def _record_decision_key(cls, rec: Any) -> str:
        return str(cls._record_value(rec, "decision_key", "") or "")

    @classmethod
    def _record_intent_ref(cls, rec: Any) -> str:
        return str(cls._record_value(rec, "intent_ref", "") or "")

    # ------------------------------------------------------------------
    # Analysis helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_confidence_drop(steps: list[CausalStep]) -> float:
        """Confidence of first accepted step − confidence of last step."""
        accepted = [s for s in steps if s.outcome in ("accepted", "decided")]
        if len(accepted) < 2:
            return 0.0
        return max(0.0, accepted[0].confidence - accepted[-1].confidence)

    @staticmethod
    def _identify_root_cause(
        steps: list[CausalStep],
        decision_records: list[dict[str, Any]],
    ) -> str:
        """Single-sentence explanation of the decisive factor."""
        # Look for the first step that changed strategy
        for step in steps:
            if step.outcome == "deferred":
                return (
                    f"Deferred at {step.layer} layer "
                    f"(confidence={step.confidence:.2f}): {step.residue_summary[:120]}"
                )
        for rec in decision_records:
            if rec.get("outcome") in ("rejected", "regret"):
                return f"Rejected decision: {rec.get('decision_key', '')} — {rec.get('rationale', '')[:120]}"  # noqa: E501
        if steps:
            last = steps[-1]
            return (
                f"Final outcome '{last.outcome}' from {last.layer} "
                f"(confidence={last.confidence:.2f})"
            )
        return "No causal data available"

    @staticmethod
    def _build_narrative(chain: CausalChain) -> str:
        """Human-readable causal story."""
        if not chain.steps:
            return "No impression data available for this impulse."

        lines = [f"Causal chain for impulse {chain.impulse_id[:12]}:"]
        for i, step in enumerate(chain.steps, 1):
            lines.append(
                f"  {i}. [{step.layer.upper()}] outcome={step.outcome} "
                f"conf={step.confidence:.2f}  {step.residue_summary[:80]}"
            )

        if chain.decision_records:
            lines.append(f"\nLinked decisions ({len(chain.decision_records)}):")
            for rec in chain.decision_records[:3]:
                lines.append(
                    f"  • {rec.get('decision_key', '?')} → {rec.get('outcome', '?')} "
                    f"(conf={rec.get('confidence', 0.0):.2f})"
                )

        if chain.total_confidence_drop > 0.05:
            lines.append(
                f"\nConfidence dropped {chain.total_confidence_drop:.2f} through the chain."
            )
        lines.append(f"\nRoot cause: {chain.root_cause}")
        return "\n".join(lines)

    @staticmethod
    def _summarise_residue(residue_json: str) -> str:
        """One-line summary from residue JSON blob."""
        try:
            import json

            data = json.loads(residue_json)
            if isinstance(data, dict):
                for key in ("answer", "best_next_action", "decision", "strategy", "output_summary"):
                    val = data.get(key)
                    if val:
                        return str(val)[:120]
        except Exception:
            pass
        return residue_json[:80] if residue_json else ""

    @staticmethod
    def _decision_rec_to_dict(rec: Any) -> dict[str, Any]:
        if isinstance(rec, dict):
            result = dict(rec)
            status = str(result.get("status") or result.get("outcome") or "").lower()
            if status and not result.get("outcome"):
                result["outcome"] = status
            return result
        status = getattr(rec, "status", "")
        status_text = getattr(status, "value", status)
        return {
            "decision_key": getattr(rec, "decision_key", ""),
            "status": str(status_text or ""),
            "outcome": str(getattr(rec, "outcome", "") or status_text or "").lower(),
            "confidence": float(getattr(rec, "confidence", 0.0) or 0.0),
            "rationale": str(getattr(rec, "rationale", "") or "")[:200],
            "intent_ref": str(getattr(rec, "intent_ref", "") or ""),
            "lineage": getattr(rec, "lineage", {}) or {},
        }
