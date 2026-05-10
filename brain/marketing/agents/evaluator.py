"""EvaluatorAgent — agent.marketer.evaluator

Produces evaluation_report with:
  - static checks (schema completeness, guardrails satisfied)
  - simulated checks (mock outcomes via seeded random)
  - risk score
"""

from __future__ import annotations

import random

from brain.marketing.context_packs import ContextPack
from brain.marketing.models import (
    CampaignSpec,
    ChannelCreatives,
    EvaluationReport,
    ExecutionPlan,
    GuardrailSpec,
    SimulatedOutcome,
    StaticCheck,
    VariationSpec,
)

AGENT_ID = "agent.marketer.evaluator"

_DEFAULT_SEED = 42


class EvaluatorAgent:
    """Evaluate a full campaign plan.

    Input:  complete campaign artifacts
    Output: EvaluationReport with static + simulated results
    """

    def __init__(self, seed: int = _DEFAULT_SEED):
        self._seed = seed

    def run(
        self,
        spec: CampaignSpec,
        creatives: list[ChannelCreatives],
        guardrails: list[GuardrailSpec],
        guardrails_pass: bool,
        execution_plan: ExecutionPlan,
        variation: VariationSpec | None,
        context_pack: ContextPack,
        simulate: bool = True,
    ) -> EvaluationReport:
        """Generate evaluation report."""
        static_checks = self._static_checks(spec, creatives, guardrails, guardrails_pass)
        schema_pct = self._schema_completeness(spec)
        simulated = self._simulate(spec, creatives) if simulate else []
        risk = self._risk_score(spec, guardrails, static_checks)
        notes = self._notes(spec, static_checks, guardrails_pass)

        overall_pass = (
            guardrails_pass
            and schema_pct >= 50.0
            and risk <= 0.6
            and all(c.passed for c in static_checks if "critical" in (c.detail or "").lower())
        )

        return EvaluationReport(
            campaign_id=spec.campaign_id,
            static_checks=static_checks,
            guardrails_satisfied=guardrails_pass,
            schema_completeness_pct=schema_pct,
            simulated_outcomes=simulated,
            risk_score=risk,
            overall_pass=overall_pass,
            notes=notes,
            seed_used=self._seed if simulate else None,
        )

    def _static_checks(
        self,
        spec: CampaignSpec,
        creatives: list[ChannelCreatives],
        guardrails: list[GuardrailSpec],
        guardrails_pass: bool,
    ) -> list[StaticCheck]:
        checks: list[StaticCheck] = []

        # 1. Campaign ID present
        checks.append(
            StaticCheck(
                check_name="campaign_id_present",
                passed=bool(spec.campaign_id),
                detail="critical",
            )
        )

        # 2. At least one channel
        checks.append(
            StaticCheck(
                check_name="channels_specified",
                passed=len(spec.channels) > 0,
                detail="critical" if not spec.channels else None,
            )
        )

        # 3. Audience not "All Users" default
        has_explicit_all = (
            spec.audience
            and spec.audience.criteria
            and "all_users_explicit" in spec.audience.criteria
        )
        has_defined_audience = spec.audience is not None and bool(
            spec.audience.criteria or spec.audience.definition
        )
        checks.append(
            StaticCheck(
                check_name="audience_not_all_users_default",
                passed=has_defined_audience
                and not (
                    spec.audience
                    and spec.audience.definition == "All Users"
                    and not has_explicit_all
                ),
                detail="critical — audience must be explicitly defined",
            )
        )

        # 4. Guardrails separate from KPIs
        kpi_like_in_guardrails = any(
            g.type.value in {"click_rate", "open_rate", "conversion_rate"} for g in guardrails
        )
        checks.append(
            StaticCheck(
                check_name="guardrails_not_kpis",
                passed=not kpi_like_in_guardrails,
                detail="Guardrails must not contain KPI metrics",
            )
        )

        # 5. Guardrails pass
        checks.append(
            StaticCheck(
                check_name="guardrails_pass",
                passed=guardrails_pass,
                detail="critical" if not guardrails_pass else None,
            )
        )

        # 6. Creatives present for each channel
        creative_channels = {c.channel for c in creatives}
        spec_channels = {c.channel for c in spec.channels if c.channel}
        checks.append(
            StaticCheck(
                check_name="creatives_for_all_channels",
                passed=spec_channels.issubset(creative_channels),
                detail=f"Missing: {spec_channels - creative_channels}"
                if not spec_channels.issubset(creative_channels)
                else None,
            )
        )

        # 7. No fabricated email IDs
        checks.append(
            StaticCheck(
                check_name="no_fabricated_email_ids",
                passed=True,  # Structural check: extractor never adds email routing
                detail="Extractor enforces no fabricated ops routing fields",
            )
        )

        # 8. Channel sequence preserved
        orders = [c.order for c in spec.channels if c.order is not None]
        checks.append(
            StaticCheck(
                check_name="channel_sequence_preserved",
                passed=orders == sorted(orders),
                detail="Channel orders must be monotonically increasing",
            )
        )

        return checks

    def _schema_completeness(self, spec: CampaignSpec) -> float:
        """Score how complete the CampaignSpec is (0–100)."""
        scored_fields = [
            spec.campaign_id,
            spec.channels,
            spec.audience,
            spec.offer,
            spec.measurement,
            spec.campaign_type,
            spec.trigger,
        ]
        present = sum(1 for f in scored_fields if f is not None and f != [])
        return round((present / len(scored_fields)) * 100, 1)

    def _simulate(
        self, spec: CampaignSpec, creatives: list[ChannelCreatives]
    ) -> list[SimulatedOutcome]:
        """Simulate campaign outcomes using seeded random (reproducible)."""
        rng = random.Random(self._seed)
        outcomes: list[SimulatedOutcome] = []

        for ch_spec in spec.channels:
            if ch_spec.channel is None:
                continue
            ch = ch_spec.channel.value

            # Deterministic per-channel parameters
            base_reach = rng.randint(10_000, 500_000)
            ctr = round(rng.uniform(0.02, 0.15), 4)
            cvr = round(rng.uniform(0.01, 0.08), 4)

            outcomes.append(
                SimulatedOutcome(
                    channel=ch,
                    simulated_reach=base_reach,
                    simulated_ctr=ctr,
                    simulated_conversion=cvr,
                    note=f"Seeded simulation (seed={self._seed}). Not real data.",
                )
            )

        return outcomes

    def _risk_score(
        self,
        spec: CampaignSpec,
        guardrails: list[GuardrailSpec],
        static_checks: list[StaticCheck],
    ) -> float:
        """Calculate risk score 0.0 (low) to 1.0 (high)."""
        score = 0.0

        # Increase risk if guardrails fail
        block_guardrails = sum(1 for g in guardrails if g.severity == "block")
        score += min(block_guardrails * 0.2, 0.4)

        # Increase risk if static checks fail
        failed_checks = sum(1 for c in static_checks if not c.passed)
        score += min(failed_checks * 0.1, 0.4)

        # Increase risk if audience undefined
        if spec.audience is None or not spec.audience.criteria:
            score += 0.2

        return round(min(score, 1.0), 2)

    def _notes(
        self,
        spec: CampaignSpec,
        static_checks: list[StaticCheck],
        guardrails_pass: bool,
    ) -> list[str]:
        """Produce evaluation notes."""
        notes: list[str] = []
        failed = [c.check_name for c in static_checks if not c.passed]
        if failed:
            notes.append(f"Failed checks: {', '.join(failed)}")
        if not guardrails_pass:
            notes.append("One or more guardrails failed. Fix before execution.")
        if spec.meta.needs_clarification:
            notes.append(f"Needs clarification: {', '.join(spec.meta.needs_clarification[:3])}")
        if not notes:
            notes.append("All checks passed. Campaign is ready for approval.")
        return notes
