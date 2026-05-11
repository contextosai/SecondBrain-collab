"""OfferAndEligibilityAgent — agent.marketer.offer_eligibility

Finalizes OfferSpec with value_rules, eligibility_rules, and truthfulness constraints.
CRITICAL: Never promise holds unless inventory_hold_tool explicitly confirms.
"""

from __future__ import annotations

from brain.marketing.context_packs import ContextPack
from brain.marketing.models import CampaignSpec, OfferSpec
from brain.marketing.tools import MarketingToolKit

AGENT_ID = "agent.marketer.offer_eligibility"


class OfferAndEligibilityAgent:
    """Finalize offer spec with eligibility rules and truthfulness constraints.

    Input:  CampaignSpec + tools_pack (pricing/inventory)
    Output: OfferSpec with value_rules, eligibility_rules, truthfulness_rules
    """

    def __init__(self, toolkit: MarketingToolKit | None = None):
        self._toolkit = toolkit or MarketingToolKit()

    def run(
        self,
        spec: CampaignSpec,
        context_pack: ContextPack,
    ) -> OfferSpec:
        """Finalize offer spec. Never invents values."""
        draft_offer = spec.offer

        if draft_offer is None:
            # No offer in brief; return minimal spec
            return OfferSpec(
                raw_type=None,
                value_rules=[],
                eligibility_rules=self._base_eligibility(spec),
                truthfulness_constraints=[
                    "No offer stated; do not invent one.",
                    "Do not use hold/booking guarantee language; inventory_hold_tool did not confirm.",  # noqa: E501
                ],
                hold_confirmed=None,
            )

        # Build value rules from draft
        value_rules = list(draft_offer.value_rules)

        # For price_drop: validate via mock pricing tool
        if draft_offer.raw_type == "price_drop":
            route = spec.geo_raw or "unknown_route"
            lob = spec.offer_lob or "flights"
            pricing = self._toolkit.pricing_history(route, lob)
            if pricing.confirmed and pricing.drop_percent is not None:
                value_rules.append(f"verified_drop_pct:{pricing.drop_percent:.1f}")
                value_rules.append(f"lowest_30d_price:{pricing.lowest_30d_price}")
            else:
                value_rules.append("drop_not_verified:use_conditional_language")

        # Check inventory hold — NEVER confirm unless tool says so
        hold_confirmed = False
        hold_ttl = None
        if draft_offer.raw_type in ("upgrade", "price_drop"):
            hold_result = self._toolkit.inventory_hold("mock_item_id")
            hold_confirmed = hold_result.hold_confirmed
            hold_ttl = hold_result.ttl_seconds if hold_confirmed else None

        # Eligibility rules
        eligibility_rules = self._base_eligibility(spec)
        if spec.audience and spec.audience.criteria:
            for c in spec.audience.criteria:
                eligibility_rules.append(f"eligible_if:{c}")

        # Truthfulness constraints
        truthfulness = list(draft_offer.truthfulness_constraints)
        if not hold_confirmed:
            truthfulness.append(
                "Do not use hold/booking guarantee language; inventory_hold_tool did not confirm."
            )
        else:
            truthfulness.append(
                f"Hold confirmed by inventory_hold_tool. TTL={hold_ttl}s. Use appropriate language."
            )
        truthfulness.append("All stated values must match pricing_history_tool output.")

        return OfferSpec(
            raw_type=draft_offer.raw_type,
            value_rules=value_rules,
            eligibility_rules=eligibility_rules,
            truthfulness_constraints=truthfulness,
            hold_confirmed=hold_confirmed if hold_confirmed else None,
            hold_ttl_seconds=hold_ttl,
        )

    def _base_eligibility(self, spec: CampaignSpec) -> list[str]:
        """Standard eligibility rules always applied."""
        rules = [
            "eligible:opted_in_channel",
            "eligible:not_on_dnd",
            "eligible:fraud_risk_low",
        ]
        if spec.trigger_lobs:
            for lob in spec.trigger_lobs:
                rules.append(f"eligible:has_activity_in_{lob}")
        return rules
