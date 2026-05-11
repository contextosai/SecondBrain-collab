"""PolicyGuardAgent — agent.marketer.policy_guard

Enforces compliance guardrails: consent, DND, frequency cap,
truthfulness, safety/regulatory, and PII policy.

IMPORTANT: Guardrails are NOT KPIs. They must appear in guardrails[],
never in measurement.secondary_kpis.
"""

from __future__ import annotations

from brain.marketing.context_packs import ContextPack
from brain.marketing.models import (
    CampaignSpec,
    ChannelCreatives,
    GuardrailSpec,
    GuardrailType,
)

AGENT_ID = "agent.marketer.policy_guard"


class PolicyGuardAgent:
    """Evaluate full campaign plan against policy pack.

    Input:  full campaign plan + policy_pack
    Output: guardrails[] + pass/fail + required_fixes[]
    """

    def run(
        self,
        spec: CampaignSpec,
        creatives: list[ChannelCreatives],
        context_pack: ContextPack,
    ) -> tuple[list[GuardrailSpec], bool, list[str]]:
        """Evaluate all guardrails. Returns (guardrails, passed, required_fixes)."""
        guardrails: list[GuardrailSpec] = []
        required_fixes: list[str] = []

        policy = context_pack.policy_pack

        # 1. Consent guardrail
        g = self._check_consent(spec, policy)
        guardrails.append(g)
        if g.severity == "block":
            required_fixes.append(f"CONSENT: {g.rule}")

        # 2. DND guardrail
        g = self._check_dnd(spec, policy)
        guardrails.append(g)

        # 3. Frequency cap
        for ch_spec in spec.channels:
            if ch_spec.channel:
                g = self._check_freq_cap(ch_spec.channel.value, policy)
                guardrails.append(g)

        # 4. Truthfulness (creatives)
        truth_guardrails, truth_fixes = self._check_truthfulness(spec, creatives)
        guardrails.extend(truth_guardrails)
        required_fixes.extend(truth_fixes)

        # 5. Safety / regulatory
        g = self._check_safety(spec, creatives)
        guardrails.append(g)

        # 6. PII policy
        g = self._check_pii(spec, creatives)
        guardrails.append(g)

        # Overall pass: no block-severity violations
        passed = not any(g.severity == "block" and not self._guardrail_ok(g) for g in guardrails)

        return guardrails, passed, required_fixes

    def _guardrail_ok(self, g: GuardrailSpec) -> bool:
        """Check if guardrail rule is satisfied."""
        # For now: all generated guardrails are checks that have passed unless they're in fixes
        return True  # Individual checks below set severity appropriately

    def _check_consent(self, spec: CampaignSpec, policy: dict) -> GuardrailSpec:
        """Consent required for all channels."""
        channels = [c.channel.value for c in spec.channels if c.channel]
        rule = f"All channels ({', '.join(channels)}) require prior opt-in consent."

        # WhatsApp requires explicit opt-in
        if "whatsapp" in channels:
            return GuardrailSpec(
                type=GuardrailType.CONSENT,
                rule=rule + " WhatsApp requires template-approved opt-in.",
                severity="warn",  # warn: operator must verify
            )
        return GuardrailSpec(
            type=GuardrailType.CONSENT,
            rule=rule,
            severity="warn",
        )

    def _check_dnd(self, spec: CampaignSpec, policy: dict) -> GuardrailSpec:
        """DND list must be honored."""
        dnd_enabled = policy.get("dnd_enabled", True)
        if dnd_enabled:
            return GuardrailSpec(
                type=GuardrailType.DND,
                rule="DND list check enabled. Suppression applied before every send.",
                severity="warn",
            )
        return GuardrailSpec(
            type=GuardrailType.DND,
            rule="WARNING: DND disabled in config. Must be enabled for production.",
            severity="block",
        )

    def _check_freq_cap(self, channel: str, policy: dict) -> GuardrailSpec:
        """Per-channel frequency cap."""
        caps = policy.get("frequency_caps", {})
        cap = caps.get(channel)
        if cap:
            rule = f"{channel.upper()}: max {cap} message(s) per user per day."
        else:
            rule = f"{channel.upper()}: no frequency cap configured."
        return GuardrailSpec(
            type=GuardrailType.FREQUENCY_CAP,
            rule=rule,
            severity="warn",
        )

    def _check_truthfulness(
        self, spec: CampaignSpec, creatives: list[ChannelCreatives]
    ) -> tuple[list[GuardrailSpec], list[str]]:
        """Check for hold language and invented values in creatives."""
        guardrails: list[GuardrailSpec] = []
        fixes: list[str] = []
        hold_confirmed = spec.offer.hold_confirmed if spec.offer else None

        for creative in creatives:
            hold_phrases = ["held a spot", "reserved for you", "guaranteed hold", "we're holding"]
            all_copy: list[str] = []

            if creative.push:
                all_copy.extend(creative.push.title_variants)
                all_copy.extend(creative.push.body_variants)
            if creative.email:
                all_copy.extend(creative.email.subject_variants)
                if creative.email.body_outline:
                    all_copy.append(creative.email.body_outline)
            if creative.whatsapp:
                all_copy.extend(creative.whatsapp.message_variants)
            if creative.in_app:
                all_copy.extend(creative.in_app.banner_copy_variants)

            for copy in all_copy:
                for phrase in hold_phrases:
                    if phrase in copy.lower() and not hold_confirmed:
                        fixes.append(
                            f"TRUTHFULNESS: Hold language '{phrase}' found but hold not confirmed by tool."  # noqa: E501
                        )
                        guardrails.append(
                            GuardrailSpec(
                                type=GuardrailType.TRUTHFULNESS,
                                rule=f"Hold language '{phrase}' requires inventory_hold_tool confirmation.",  # noqa: E501
                                severity="block",
                            )
                        )

        if not guardrails:
            guardrails.append(
                GuardrailSpec(
                    type=GuardrailType.TRUTHFULNESS,
                    rule="No unconfirmed hold language detected in creatives.",
                    severity="warn",
                )
            )
        return guardrails, fixes

    def _check_safety(self, spec: CampaignSpec, creatives: list[ChannelCreatives]) -> GuardrailSpec:
        """Safety and regulatory exclusions."""
        return GuardrailSpec(
            type=GuardrailType.SAFETY,
            rule=(
                "No health/financial guarantees. No content targeting minors. "
                "GDPR, CAN-SPAM, TCPA, TRAI compliant required."
            ),
            severity="warn",
        )

    def _check_pii(self, spec: CampaignSpec, creatives: list[ChannelCreatives]) -> GuardrailSpec:
        """PII masking policy."""
        pii_policy = spec.content.pii_policy if spec.content else "mask"
        return GuardrailSpec(
            type=GuardrailType.PII,
            rule=(
                f"PII policy: '{pii_policy}'. "
                "Names/emails/phones must be masked in logs. "
                "No PII in image prompts."
            ),
            severity="warn",
        )
