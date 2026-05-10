"""AudiencePlannerAgent — agent.marketer.audience_planner

Refines AudienceSpec from draft CampaignSpec.
MUST eliminate "All Users" defaults unless explicitly stated in brief.
"""

from __future__ import annotations

from brain.marketing.context_packs import ContextPack
from brain.marketing.models import AudienceSpec, CampaignSpec, TriggerSpec

AGENT_ID = "agent.marketer.audience_planner"


class AudiencePlannerAgent:
    """Refine audience + trigger mapping from draft CampaignSpec.

    Input:  draft CampaignSpec + ContextPack
    Output: Updated AudienceSpec (criteria/exclusions/trigger mapping/suppression)
    """

    def run(
        self,
        spec: CampaignSpec,
        context_pack: ContextPack,
    ) -> AudienceSpec:
        """Refine audience from draft spec. Never defaults to All Users."""
        draft_audience = spec.audience
        draft_trigger = spec.trigger

        # Build refined criteria
        criteria: list[str] = list(draft_audience.criteria) if draft_audience else []
        exclude_criteria: list[str] = self._build_exclusions(spec)
        definition = draft_audience.definition if draft_audience else None
        lobs = list(spec.trigger_lobs) if spec.trigger_lobs else []

        # Attach LOB filter to criteria
        if lobs and "all_users_explicit" not in criteria:
            for lob in lobs:
                lob_criterion = f"lob:{lob}"
                if lob_criterion not in criteria:
                    criteria.append(lob_criterion)

        # Trigger mapping
        trigger_mapping: TriggerSpec | None = draft_trigger
        if draft_trigger and draft_trigger.event:
            trigger_mapping = TriggerSpec(
                event=draft_trigger.event,
                lookback_hours=draft_trigger.lookback_hours,
                suppression_hours=self._suppression_hours(spec),
                conditions=self._trigger_conditions(spec, criteria),
            )

        # Validate: never allow bare "All Users" without explicit brief statement
        if "all_users_explicit" not in criteria and (definition == "All Users" or not criteria):
            criteria.append("segment:defined_in_brief_only")
            definition = None  # Reset to avoid "All Users" propagation

        return AudienceSpec(
            definition=definition,
            criteria=criteria,
            exclude_criteria=exclude_criteria,
            trigger_mapping=trigger_mapping,
            lobs=lobs,
        )

    def _build_exclusions(self, spec: CampaignSpec) -> list[str]:
        """Standard exclusions always applied."""
        exclusions = [
            "exclude:dnd_registered",
            "exclude:unsubscribed",
            "exclude:recently_messaged_24h",
        ]
        # For rescue campaigns: exclude already-converted
        if spec.campaign_type == "rescue":
            exclusions.append("exclude:already_converted")
        # For promotional: exclude already-purchased
        if spec.campaign_type == "promotional":
            exclusions.append("exclude:purchased_in_last_24h")
        return exclusions

    def _suppression_hours(self, spec: CampaignSpec) -> int:
        """Default suppression window based on campaign type."""
        suppression = {
            "transactional": 4,
            "promotional": 24,
            "lifecycle": 48,
            "rescue": 2,
        }
        return suppression.get(spec.campaign_type or "promotional", 24)

    def _trigger_conditions(self, spec: CampaignSpec, criteria: list[str]) -> list[str]:
        """Build trigger conditions from criteria."""
        conditions: list[str] = []
        for c in criteria:
            if c.startswith("lob:"):
                conditions.append(f"filter_by_{c}")
            elif c.startswith("price_filter:"):
                conditions.append(c)
        return conditions
