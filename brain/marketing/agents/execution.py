"""ExecutionPlannerAgent — agent.marketer.execution_planner

Produces a sequenced execution plan with trigger wiring,
suppression checks, rate-limit plan, and dry-run steps.
"""

from __future__ import annotations

from brain.marketing.context_packs import ContextPack
from brain.marketing.models import (
    CampaignSpec,
    ChannelCreatives,
    ExecutionPlan,
    ExecutionStep,
    GuardrailSpec,
)

AGENT_ID = "agent.marketer.execution_planner"


class ExecutionPlannerAgent:
    """Build execution plan for a campaign.

    Input:  CampaignSpec + guardrails
    Output: ExecutionPlan with ordered steps + suppression + rate limits
    """

    def run(
        self,
        spec: CampaignSpec,
        creatives: list[ChannelCreatives],
        guardrails: list[GuardrailSpec],
        context_pack: ContextPack,
        dry_run: bool = True,
    ) -> ExecutionPlan:
        """Build ordered execution plan."""
        steps: list[ExecutionStep] = []

        # Sort channels by order
        sorted_channels = sorted(spec.channels, key=lambda c: c.order or 999)

        for i, ch_spec in enumerate(sorted_channels, start=1):
            if ch_spec.channel is None:
                continue

            ch_name = ch_spec.channel.value
            trigger_condition = self._trigger_condition(spec, i)
            suppression = self._suppression_check(spec, ch_name)
            rate_limit = self._rate_limit(ch_name, context_pack)
            dry_run_note = (
                f"DRY RUN: Would send to eligible users on {ch_name.upper()}." if dry_run else None
            )

            steps.append(
                ExecutionStep(
                    step=i,
                    channel=ch_name,
                    action=f"send_{ch_name}",
                    trigger_condition=trigger_condition,
                    suppression_check=suppression,
                    rate_limit=rate_limit,
                    dry_run_note=dry_run_note,
                )
            )

        # Suppression lists
        suppression_lists = ["dnd_global", "channel_unsubscribed", "recently_sent"]
        if spec.campaign_type == "rescue":
            suppression_lists.append("already_converted")

        # Rate limit plan
        rate_limit_plan = "Respect per-channel daily caps. Use batch sending with jitter."

        return ExecutionPlan(
            steps=steps,
            total_channels=len(steps),
            dry_run=dry_run,
            suppression_lists=suppression_lists,
            rate_limit_plan=rate_limit_plan,
        )

    def _trigger_condition(self, spec: CampaignSpec, step: int) -> str:
        """Build trigger condition for a step."""
        if step == 1 and spec.trigger:
            event = spec.trigger.event or "campaign_start"
            lookback = spec.trigger.lookback_hours
            if lookback:
                return f"on:{event} within last {lookback}h"
            return f"on:{event}"
        elif step == 1:
            return "on:campaign_start"
        else:
            # Subsequent steps trigger after previous
            return f"after_step_{step - 1}_sent"

    def _suppression_check(self, spec: CampaignSpec, channel: str) -> str:
        """Suppression check description for a channel."""
        hours = 24
        if spec.campaign_type == "rescue":
            hours = 2
        elif spec.campaign_type == "transactional":
            hours = 4
        return f"check:dnd + check:no_send_in_last_{hours}h_on_{channel}"

    def _rate_limit(self, channel: str, context_pack: ContextPack) -> str:
        """Per-channel rate limit."""
        caps = context_pack.policy_pack.get("frequency_caps", {})
        cap = caps.get(channel, 1)
        return f"max_{cap}_per_user_per_day"
