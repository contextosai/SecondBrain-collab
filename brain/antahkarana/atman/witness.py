"""Witness/Sakshi audit surface for meta-cognitive quality assessment.

``AtmanWitness`` remains the compatibility class name and ``LayerID.ATMAN``
remains the persisted layer id. Operator-facing code should describe this as a
witness-style audit surface, not machine consciousness.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impression, Impulse, LayerID
from brain.antahkarana.prompting import complete_json_prompt

_MAX_OBSERVATIONS = 100


@dataclass
class AtmanReport:
    """Summary of the witness layer's audit assessment."""

    uncertainty: float  # 0=certain, 1=total uncertainty
    coherence: float  # 0=incoherent, 1=fully coherent
    quality: float  # 0=poor, 1=excellent
    observation_count: int = 0
    samadhi_achieved: bool = False
    moksha_index: float = 0.0
    recommendations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "uncertainty": round(self.uncertainty, 3),
            "coherence": round(self.coherence, 3),
            "quality": round(self.quality, 3),
            "observation_count": self.observation_count,
            "clarity_threshold_reached": self.samadhi_achieved,
            "detachment_index": round(self.moksha_index, 3),
            "samadhi_achieved": self.samadhi_achieved,
            "moksha_index": round(self.moksha_index, 3),
            "recommendations": self.recommendations,
        }


class AtmanWitness:
    """Witness/Sakshi audit layer that observes impressions and assesses quality."""

    layer_id: LayerID = LayerID.ATMAN

    def __init__(self, config: AntahkaranaConfig) -> None:
        self._config = config
        self._observations: list[Impression] = []

    # ------------------------------------------------------------------
    # Observation
    # ------------------------------------------------------------------

    def observe(self, impression: Impression) -> None:
        """Add an impression to the observation window."""
        self._observations.append(impression)
        if len(self._observations) > _MAX_OBSERVATIONS:
            self._observations = self._observations[-_MAX_OBSERVATIONS:]

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    def report(self) -> AtmanReport:
        """Compute a meta-cognitive assessment from recent observations."""
        if not self._observations:
            return AtmanReport(
                uncertainty=1.0,
                coherence=0.0,
                quality=0.0,
                observation_count=0,
                samadhi_achieved=False,
                moksha_index=0.0,
                recommendations=["no observations yet"],
            )

        obs = self._observations
        count = len(obs)

        # Compatibility metric: estimate detachment from identity attachment
        # and regret signals, without implying consciousness.
        ego_attachments = []
        regrets_count = 0
        karma_count = 0

        for o in obs:
            res = o.residue or {}
            # Check Ahamkara ego attachment
            if "ego_attachment" in res:
                ego_attachments.append(res["ego_attachment"])

            # Check Karma effects
            effects = res.get("effects", {})
            if isinstance(effects, dict):
                if "regret" in effects:
                    karma_count += 1
                    if effects["regret"] is True:
                        regrets_count += 1

        avg_ego = sum(ego_attachments) / len(ego_attachments) if ego_attachments else 1.0
        purity_ratio = 1.0 - (regrets_count / max(1, karma_count)) if karma_count > 0 else 0.5

        # Backward-compatible field name; operator-facing APIs also expose this
        # as detachment_index.
        detached_ego = max(0.0, avg_ego - 0.1) / 0.9 if ego_attachments else 1.0
        moksha_index = (1.0 - detached_ego) * purity_ratio

        samadhi_achieved = moksha_index > 0.95

        # Uncertainty: 1 - average confidence
        avg_confidence = sum(o.confidence for o in obs) / count
        uncertainty = 1.0 - avg_confidence

        # Coherence: ratio of accepted outcomes
        accepted = sum(1 for o in obs if o.outcome == "accepted")
        coherence = accepted / count

        # Backward-compatible clarity threshold: when the audit signal is very
        # strong, force uncertainty/coherence to the best deterministic state.
        if samadhi_achieved:
            uncertainty = 0.0
            coherence = 1.0

        # Quality: coherence * (1 - uncertainty)
        quality = coherence * (1.0 - uncertainty)

        # Recommendations
        recommendations: list[str] = []
        if samadhi_achieved:
            recommendations.append("audit clarity threshold reached")
        else:
            if uncertainty > 0.6:
                recommendations.append("consider more sources")
            if coherence < 0.5:
                recommendations.append("contradictions detected")
            if quality < 0.3:
                recommendations.append("overall quality is low")

        return AtmanReport(
            uncertainty=uncertainty,
            coherence=coherence,
            quality=quality,
            observation_count=count,
            samadhi_achieved=samadhi_achieved,
            moksha_index=moksha_index,
            recommendations=recommendations,
        )

    # ------------------------------------------------------------------
    # LayerHandler protocol
    # ------------------------------------------------------------------

    def handle(self, impulse: Impulse, ctx: Any = None) -> Impression:
        """Process an impulse through the Witness/Sakshi audit layer."""
        if impulse.kind == "decide":
            return self._decide(impulse)

        if impulse.kind == "reflect":
            r = self.report()
            # Gap #7: include recent decision outcomes in reflection so the
            # witness can comment on decision quality trends.
            decision_summary = self._fetch_decision_summary(impulse, ctx)
            prompt_invocation = complete_json_prompt(
                "antahkarana.atman.reflection",
                variables={
                    "observations_json": json.dumps(
                        [
                            {
                                "layer": obs.layer.value,
                                "outcome": obs.outcome,
                                "confidence": obs.confidence,
                            }
                            for obs in self._observations[-10:]
                        ],
                        default=str,
                    ),
                    "uncertainty": f"{r.uncertainty:.4f}",
                    "coherence": f"{r.coherence:.4f}",
                    "quality": f"{r.quality:.4f}",
                    "decision_summary": decision_summary,
                },
                ctx=ctx,
            )
            return Impression(
                impulse_id=impulse.impulse_id,
                layer=self.layer_id,
                outcome="accepted",
                residue={
                    **r.to_dict(),
                    "reflection": prompt_invocation.response or {},
                    "prompt_id": prompt_invocation.prompt_id,
                    "prompt_render_hash": prompt_invocation.render_hash,
                },
                confidence=r.quality,
            )

        # Regular impulse — observe and pass through
        imp = Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome="accepted",
            residue={"observed": True},
            confidence=0.7,
        )
        self.observe(imp)
        return imp

    def _decide(self, impulse: Impulse) -> Impression:
        """Audit and optionally veto Buddhi's proposal.

        This keeps the historical ``atman_decide`` API but interprets it as a
        witness-style audit gate. We score ``chitta_vritti_pull`` from how much
        of the proposal context is Chitta-sourced, attenuate it by the
        compatibility ``moksha_index``/``detachment_index`` signal, and tag weak
        proposals as vritti-bound. If quality is low and veto-on-low-quality is
        enabled, the witness rejects.
        """
        payload = impulse.payload or {}
        proposed_plan = payload.get("plan")
        buddhi_confidence = float(payload.get("confidence", 0.5))

        report = self.report()
        moksha = report.moksha_index

        # Estimate raw vritti pull from how much of the working context comes
        # from Chitta (semantic / episodic recall) vs fresh perception.
        context_items = payload.get("context_items") or []
        if isinstance(context_items, list) and context_items:
            chitta_sourced = sum(
                1
                for item in context_items
                if isinstance(item, dict)
                and str(item.get("source", "")).lower()
                in {"chitta", "memory", "episodic", "semantic", "long_term"}
            )
            raw_pull = chitta_sourced / len(context_items)
        else:
            raw_pull = 0.0

        # The detachment signal attenuates the pull of stored tendencies.
        chitta_vritti_pull = raw_pull * (1.0 - moksha)
        vritti_bound = chitta_vritti_pull >= self._config.chitta_vritti_pull_threshold

        # Veto path: only when explicitly enabled and witness quality is poor.
        veto = (
            self._config.atman_veto_on_low_quality
            and report.quality < self._config.atman_veto_quality_threshold
        )
        # The backward-compatible clarity threshold blocks veto when the audit
        # signal is already strong.
        if report.samadhi_achieved:
            veto = False

        outcome = "rejected" if veto else "accepted"

        # Adjust ratified confidence: vritti-bound decisions get attenuated;
        # clarity-threshold mode ratifies at high confidence.
        if report.samadhi_achieved:
            ratified_confidence = max(buddhi_confidence, 0.9)
        elif vritti_bound:
            ratified_confidence = buddhi_confidence * (1.0 - chitta_vritti_pull)
        else:
            ratified_confidence = buddhi_confidence

        residue: dict[str, Any] = {
            "ratified": not veto,
            "ratified_plan": proposed_plan if not veto else None,
            "ratified_confidence": ratified_confidence,
            "chitta_vritti_pull": round(chitta_vritti_pull, 3),
            "vritti_bound": vritti_bound,
            "detachment_index": round(moksha, 3),
            "clarity_threshold_reached": report.samadhi_achieved,
            "moksha_index": round(moksha, 3),
            "samadhi_achieved": report.samadhi_achieved,
            "witness_quality": round(report.quality, 3),
        }
        if veto:
            residue["veto_reason"] = (
                f"witness quality {report.quality:.2f} below "
                f"threshold {self._config.atman_veto_quality_threshold:.2f}"
            )

        imp = Impression(
            impulse_id=impulse.impulse_id,
            layer=self.layer_id,
            outcome=outcome,
            residue=residue,
            confidence=ratified_confidence,
        )
        # The witness also observes its own audit decision.
        self.observe(imp)
        return imp

    def _fetch_decision_summary(self, impulse: Impulse, ctx: Any) -> str:
        """Return a brief summary of recent decision outcomes for reflection (Gap #7)."""
        decision_store = None
        if isinstance(ctx, dict):
            decision_store = ctx.get("decision_store")
        if decision_store is None:
            return "no decision store available"

        trace_id = impulse.payload.get("trace_id", "")
        try:
            # Fetch decisions from this trace if possible, fallback to recent
            if trace_id:
                records = decision_store.query(run_id=trace_id, limit=10)
            else:
                records = decision_store.query(limit=10)
        except Exception:
            return "decision history unavailable"

        if not records:
            return "no decisions recorded"

        total = len(records)
        decided = sum(1 for r in records if str(r.get("status", "")).upper() == "DECIDED")
        rejected = sum(1 for r in records if str(r.get("status", "")).upper() == "REJECTED")
        avg_conf = sum(float(r.get("confidence", 0.5)) for r in records) / total

        return (
            f"recent_decisions={total} decided={decided} rejected={rejected} "
            f"avg_confidence={avg_conf:.2f}"
        )

    def health(self) -> dict[str, Any]:
        """Return health/status information for the Witness/Sakshi layer."""
        r = self.report()
        return {
            "observation_count": r.observation_count,
            "clarity_threshold_reached": r.samadhi_achieved,
            "detachment_index": round(r.moksha_index, 3),
            "samadhi_achieved": r.samadhi_achieved,
            "moksha_index": round(r.moksha_index, 3),
            "uncertainty": round(r.uncertainty, 3),
            "coherence": round(r.coherence, 3),
            "quality": round(r.quality, 3),
            "recommendations": r.recommendations,
        }
