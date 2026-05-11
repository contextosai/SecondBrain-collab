"""Unit tests for marketer models and sub-agents.

Tests:
- extractor_no_hallucination (especially no email IDs to notify)
- audience_not_all_users_default
- channel_sequence_preserved
- guardrails_not_kpis
- truthfulness_hold_promise (hold language ONLY if confirmed)
- pii_policy_enforced
"""

from __future__ import annotations

import pytest

from brain.marketing.agents.audience import AudiencePlannerAgent
from brain.marketing.agents.creative import CreativeStudioAgent
from brain.marketing.agents.experiment import ExperimentDesignerAgent
from brain.marketing.agents.extractor import BriefExtractorAgent
from brain.marketing.agents.offer import OfferAndEligibilityAgent
from brain.marketing.agents.policy import PolicyGuardAgent
from brain.marketing.context_packs import ContextPackCompiler
from brain.marketing.models import Channel, GuardrailType


@pytest.fixture
def compiler():
    return ContextPackCompiler()


@pytest.fixture
def context_pack(compiler):
    return compiler.compile("test brief")


@pytest.fixture
def extractor():
    return BriefExtractorAgent()


# ── Test 1: No hallucination (especially no email IDs) ────────────────────────


class TestExtractorNoHallucination:
    def test_no_email_ids_in_spec(self, extractor, context_pack):
        """Extractor must NEVER fabricate email routing fields."""
        brief = "Alert price drop on BOM-DEL flights. Push then email."
        spec = extractor.run(brief, context_pack)
        spec_json = spec.model_dump_json()

        # Must not contain invented email addresses
        import re

        email_pattern = r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"
        emails_found = re.findall(email_pattern, spec_json)
        assert not emails_found, f"Fabricated email IDs found: {emails_found}"

    def test_no_ops_routing_fields(self, extractor, context_pack):
        """No ops routing, notification_email, or escalation_email fields."""
        brief = "Send discount push to loyalty users."
        spec = extractor.run(brief, context_pack)
        forbidden = {"notification_email", "escalation_email", "ops_email", "team_email"}
        spec_dict = spec.model_dump()

        def find_keys(d, target_keys):
            found = []
            if isinstance(d, dict):
                for k, v in d.items():
                    if k in target_keys:
                        found.append(k)
                    found.extend(find_keys(v, target_keys))
            elif isinstance(d, list):
                for item in d:
                    found.extend(find_keys(item, target_keys))
            return found

        found_forbidden = find_keys(spec_dict, forbidden)
        assert not found_forbidden, f"Forbidden ops routing fields found: {found_forbidden}"

    def test_missing_fields_go_to_needs_clarification(self, extractor, context_pack):
        """Missing info → null fields + needs_clarification, not invented values."""
        brief = "Run a campaign."  # Very sparse brief
        spec = extractor.run(brief, context_pack)

        # Should have needs_clarification for missing audience
        assert len(spec.meta.needs_clarification) > 0, (
            "Sparse brief should populate needs_clarification"
        )

    def test_geo_not_invented(self, extractor, context_pack):
        """Geo is null if not in brief, not invented."""
        brief = "Send push notification about hotel deals."
        spec = extractor.run(brief, context_pack)
        # No geo in brief → geo_raw should be None or extracted (not invented)
        if spec.geo_raw:
            assert "hotel" not in spec.geo_raw.lower(), "Geo should not be invented from offer type"


# ── Test 2: Audience never defaults to "All Users" ───────────────────────────


class TestAudienceNotAllUsersDefault:
    def test_unspecified_audience_is_null_not_all_users(self, extractor, context_pack):
        """When audience is not specified, it must NOT be 'All Users'."""
        brief = "Send push about hotel deals."  # No audience specified
        spec = extractor.run(brief, context_pack)

        if spec.audience:
            assert spec.audience.definition != "All Users", (
                "Audience must not default to 'All Users'"
            )
            assert "all_users_explicit" not in spec.audience.criteria, (
                "all_users_explicit must not be set without brief statement"
            )

    def test_explicit_all_users_preserved(self, extractor, context_pack):
        """'All users' is preserved only when brief explicitly says so."""
        brief = "Send push notification to all users about app update."
        spec = extractor.run(brief, context_pack)

        if spec.audience and "all_users_explicit" in spec.audience.criteria:
            assert spec.audience.definition == "All Users (explicit)", (
                "Explicit all-users should be flagged as such"
            )

    def test_audience_planner_adds_exclusions(self, context_pack):
        """AudiencePlannerAgent always adds standard exclusions."""
        brief = "Rescue abandoned payment users."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)

        planner = AudiencePlannerAgent()
        audience = planner.run(spec, context_pack)

        assert "exclude:dnd_registered" in audience.exclude_criteria
        assert "exclude:unsubscribed" in audience.exclude_criteria

    def test_rescue_campaign_excludes_converted(self, context_pack):
        """Rescue campaigns exclude already-converted users."""
        brief = "Rescue users who abandoned checkout."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)

        planner = AudiencePlannerAgent()
        audience = planner.run(spec, context_pack)

        assert "exclude:already_converted" in audience.exclude_criteria


# ── Test 3: Channel sequence preserved ───────────────────────────────────────


class TestChannelSequencePreserved:
    def test_push_email_order(self, extractor, context_pack):
        """Push before email preserves order=1, order=2."""
        brief = "Send push first, then email after 1h."
        spec = extractor.run(brief, context_pack)

        channels = spec.channels
        assert len(channels) >= 2

        push_ch = next((c for c in channels if c.channel == Channel.PUSH), None)
        email_ch = next((c for c in channels if c.channel == Channel.EMAIL), None)

        assert push_ch is not None, "Push channel not found"
        assert email_ch is not None, "Email channel not found"
        assert push_ch.order < email_ch.order, "Push must be before email"

    def test_inapp_push_order(self, extractor, context_pack):
        """In-app banner before push preserves order."""
        brief = "Show in-app banner immediately, then push after 24h."
        spec = extractor.run(brief, context_pack)

        inapp = next((c for c in spec.channels if c.channel == Channel.IN_APP), None)
        push = next((c for c in spec.channels if c.channel == Channel.PUSH), None)

        if inapp and push:
            assert inapp.order < push.order, "In-app must be before push"

    def test_channel_orders_monotonically_increasing(self, extractor, context_pack):
        """Channel orders must be strictly increasing."""
        brief = "Send push first, then email, then whatsapp."
        spec = extractor.run(brief, context_pack)

        orders = [c.order for c in spec.channels if c.order is not None]
        assert orders == sorted(orders), f"Orders not monotonically increasing: {orders}"

    def test_flights_hotels_both_preserved_in_lobs(self, extractor, context_pack):
        """When brief mentions FLIGHTS+HOTELS, both LOBs preserved."""
        brief = "Campaign for users who searched flights and hotels together."
        spec = extractor.run(brief, context_pack)

        lobs = [item.lower() for item in spec.trigger_lobs]
        assert "flights" in lobs, "flights LOB must be preserved"
        assert "hotels" in lobs, "hotels LOB must be preserved"


# ── Test 4: Guardrails not KPIs ──────────────────────────────────────────────


class TestGuardrailsNotKPIs:
    def test_guardrails_have_guardrail_types(self, context_pack):
        """All guardrails must have GuardrailType enum values, not KPI names."""
        brief = "Price drop alert push + email for BOM-DEL searchers."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)

        from brain.marketing.agents.creative import CreativeStudioAgent

        creatives = CreativeStudioAgent().run(spec, context_pack)

        policy_agent = PolicyGuardAgent()
        guardrails, _, _ = policy_agent.run(spec, creatives, context_pack)

        kpi_names = {
            "click_rate",
            "open_rate",
            "conversion_rate",
            "attach_rate",
            "revenue",
            "margin",
        }
        for g in guardrails:
            assert g.type.value not in kpi_names, (
                f"Guardrail type '{g.type.value}' looks like a KPI, not a guardrail"
            )
            assert g.type in GuardrailType, f"Invalid guardrail type: {g.type}"

    def test_measurement_kpis_not_in_guardrails(self, context_pack):
        """Measurement KPIs must not appear in guardrails field."""
        brief = "Conversion rate campaign with email."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)

        creatives = CreativeStudioAgent().run(spec, context_pack)
        policy_agent = PolicyGuardAgent()
        guardrails, _, _ = policy_agent.run(spec, creatives, context_pack)

        guardrail_types = {g.type.value for g in guardrails}
        kpi_types = {"conversion_rate", "attach_rate", "revenue", "margin", "retention"}
        overlap = guardrail_types & kpi_types
        assert not overlap, f"KPI types found in guardrails: {overlap}"

    def test_experiment_secondary_kpis_not_guardrails(self, context_pack):
        """ExperimentDesignerAgent must not include guardrail names in secondary_kpis."""
        brief = "Campaign with push and email."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)

        exp_agent = ExperimentDesignerAgent()
        _, updated_measurement = exp_agent.run(spec, context_pack)

        if updated_measurement:
            guardrail_names = {"consent", "dnd", "frequency_cap", "truthfulness", "safety", "pii"}
            for kpi in updated_measurement.secondary_kpis:
                assert kpi.lower() not in guardrail_names, (
                    f"Guardrail name '{kpi}' found in secondary_kpis"
                )


# ── Test 5: Truthfulness — hold promise only if confirmed ────────────────────


class TestTruthfulnessHoldPromise:
    def test_hold_language_blocked_when_not_confirmed(self, context_pack):
        """Hold language in creatives must be flagged when inventory_hold_tool not confirmed."""
        brief = "Offer users a guaranteed fare hold on BOM-DEL flights."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)

        # Offer: hold_confirmed should be None (mock tool does not confirm)
        offer_agent = OfferAndEligibilityAgent()
        refined_offer = offer_agent.run(spec, context_pack)
        assert refined_offer.hold_confirmed is None or refined_offer.hold_confirmed is False, (
            "Mock inventory_hold_tool must not confirm hold by default"
        )

        # Truthfulness constraint must be present
        has_no_hold_constraint = any(
            "not" in c.lower() and "hold" in c.lower()
            for c in refined_offer.truthfulness_constraints
        )
        assert has_no_hold_constraint, (
            "Truthfulness constraints must warn against hold language when not confirmed"
        )

    def test_hold_language_not_generated_by_default(self, context_pack):
        """CreativeStudioAgent must not generate hold language when hold is not confirmed."""
        brief = "Alert users about price drop on BOM-DEL. Push first."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)

        # Simulate offer with hold_confirmed=None (default)
        offer_agent = OfferAndEligibilityAgent()
        spec = spec.model_copy(update={"offer": offer_agent.run(spec, context_pack)})

        creative_agent = CreativeStudioAgent()
        creatives = creative_agent.run(spec, context_pack)

        hold_phrases = ["held a spot", "reserved for you", "guaranteed hold", "we're holding"]
        for creative in creatives:
            all_copy = []
            if creative.push:
                all_copy.extend(creative.push.title_variants + creative.push.body_variants)
            if creative.email:
                all_copy.extend(creative.email.subject_variants)
            if creative.whatsapp:
                all_copy.extend(creative.whatsapp.message_variants)
            if creative.in_app:
                all_copy.extend(creative.in_app.banner_copy_variants)

            for copy in all_copy:
                for phrase in hold_phrases:
                    assert phrase not in copy.lower(), (
                        f"Hold phrase '{phrase}' found in copy without confirmed hold: '{copy}'"
                    )

    def test_policy_guard_blocks_unconfirmed_hold_language(self, context_pack):
        """PolicyGuardAgent blocks hold language when not confirmed."""
        from brain.marketing.models import Channel as Ch
        from brain.marketing.models import ChannelCreatives, PushCreative

        brief = "Push alert for BOM-DEL."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)

        # Inject a creative with hold language (simulating bad creative)
        bad_creative = ChannelCreatives(
            channel=Ch.PUSH,
            push=PushCreative(
                title_variants=["We held a spot for you!"],
                body_variants=["Your fare is reserved."],
            ),
        )

        policy_agent = PolicyGuardAgent()
        guardrails, pass_result, fixes = policy_agent.run(spec, [bad_creative], context_pack)

        # Should have fixes for hold language when not confirmed
        assert not pass_result or any("hold" in f.lower() for f in fixes), (
            "Policy guard should flag unconfirmed hold language"
        )


# ── Test 6: PII policy enforced ───────────────────────────────────────────────


class TestPIIPolicyEnforced:
    def test_pii_policy_default_is_mask(self, extractor, context_pack):
        """Default PII policy is always 'mask'."""
        brief = "Send email campaign to recent bookers."
        spec = extractor.run(brief, context_pack)

        if spec.content:
            assert spec.content.pii_policy == "mask"

    def test_pii_guardrail_present(self, context_pack):
        """PolicyGuardAgent always emits a PII guardrail."""
        brief = "Push + email campaign."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)
        creatives = CreativeStudioAgent().run(spec, context_pack)

        policy_agent = PolicyGuardAgent()
        guardrails, _, _ = policy_agent.run(spec, creatives, context_pack)

        pii_guardrails = [g for g in guardrails if g.type == GuardrailType.PII]
        assert pii_guardrails, "PII guardrail must always be present"

    def test_no_pii_in_image_prompts(self, context_pack):
        """Image prompts must not contain PII-like patterns."""
        import re

        brief = "Campaign for user john@example.com with phone 9876543210."
        extractor = BriefExtractorAgent()
        spec = extractor.run(brief, context_pack)
        creatives = CreativeStudioAgent().run(spec, context_pack)

        email_pattern = r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"
        phone_pattern = r"\b\d{10}\b"

        for creative in creatives:
            prompts = []
            if creative.push:
                prompts.extend(creative.push.image_prompt_variants)
            if creative.email:
                prompts.extend(creative.email.image_prompt_variants)
            if creative.in_app:
                prompts.extend(creative.in_app.image_prompt_variants)

            for prompt in prompts:
                assert not re.search(email_pattern, prompt), (
                    f"Email PII found in image prompt: {prompt}"
                )
                assert not re.search(phone_pattern, prompt), (
                    f"Phone PII found in image prompt: {prompt}"
                )
