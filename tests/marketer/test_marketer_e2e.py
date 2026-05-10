"""End-to-end smoke tests for the marketer agent.

Validates 3 demo briefs:
1. Price Drop Alert (push + email)
2. Experiences Add-On (in_app + push)
3. Payment Rescue (push + email)

Each run validates:
- JSON schema (CampaignSpec valid)
- No invented email IDs
- Audience not "All Users" default
- Guardrails captured as guardrails[] (not KPIs)
- Channel sequencing preserved
- In-app channel present when brief includes it
- FLIGHTS+HOTELS preserved when brief says so
- Truthfulness: hold language appears only if confirmed
- Decision records count >= 6
- Outputs reproducible (same brief => same JSON when seed fixed)
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from brain.marketing.orchestrator import run_marketer
from brain.marketing.models import Channel


# ── Demo Briefs ───────────────────────────────────────────────────────────────

BRIEF_PRICE_DROP = (
    "Alert users who searched BOM-DEL in the last 7 days about a 20% price drop on flights. "
    "Send push immediately, then email after 1h if not clicked."
)

BRIEF_EXPERIENCES = (
    "Upsell experiences add-on to users who booked a hotel in the last 2 weeks. "
    "Show in-app banner immediately, then push after 24h. KPI: attach rate."
)

BRIEF_PAYMENT_RESCUE = (
    "Recover users who abandoned payment checkout in the last 2 hours. "
    "Push immediately, email after 1h. Exclude already-converted users."
)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _find_emails(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text)


# ── Test class ────────────────────────────────────────────────────────────────


class TestMarketerE2E:
    @pytest.fixture(scope="class")
    def result_price_drop(self):
        return run_marketer(BRIEF_PRICE_DROP, seed=42, simulate=True)

    @pytest.fixture(scope="class")
    def result_experiences(self):
        return run_marketer(BRIEF_EXPERIENCES, seed=42, simulate=True)

    @pytest.fixture(scope="class")
    def result_rescue(self):
        return run_marketer(BRIEF_PAYMENT_RESCUE, seed=42, simulate=True)

    # --- Price Drop Alert ---------------------------------------------------

    def test_price_drop_no_error(self, result_price_drop):
        assert result_price_drop.error is None, f"Run failed: {result_price_drop.error}"

    def test_price_drop_has_campaign_id(self, result_price_drop):
        assert result_price_drop.campaign_id
        assert result_price_drop.campaign_id.startswith("camp_")

    def test_price_drop_schema_valid(self, result_price_drop):
        """CampaignSpec must be valid Pydantic model (schema round-trip)."""
        from brain.marketing.models import CampaignSpec

        spec_dict = result_price_drop.artifacts.campaign_spec.model_dump(mode="json")
        spec_reloaded = CampaignSpec.model_validate(spec_dict)
        assert spec_reloaded.campaign_id == result_price_drop.artifacts.campaign_spec.campaign_id

    def test_price_drop_no_email_ids(self, result_price_drop):
        """No fabricated email addresses in any output."""
        spec_json = result_price_drop.artifacts.campaign_spec.model_dump_json()
        emails = _find_emails(spec_json)
        assert not emails, f"Fabricated emails found in price drop spec: {emails}"

    def test_price_drop_has_push_and_email(self, result_price_drop):
        """Push + email channels present."""
        spec = result_price_drop.artifacts.campaign_spec
        channels = {c.channel for c in spec.channels if c.channel}
        assert Channel.PUSH in channels, "Push channel missing"
        assert Channel.EMAIL in channels, "Email channel missing"

    def test_price_drop_push_before_email(self, result_price_drop):
        """Push order < email order (sequence preserved)."""
        spec = result_price_drop.artifacts.campaign_spec
        push = next((c for c in spec.channels if c.channel == Channel.PUSH), None)
        email = next((c for c in spec.channels if c.channel == Channel.EMAIL), None)
        if push and email:
            assert push.order < email.order, "Push must come before email"

    def test_price_drop_flights_lob(self, result_price_drop):
        """Flights LOB preserved."""
        spec = result_price_drop.artifacts.campaign_spec
        assert "flights" in spec.trigger_lobs

    def test_price_drop_audience_not_all_users(self, result_price_drop):
        """Audience must not be 'All Users' default."""
        spec = result_price_drop.artifacts.campaign_spec
        if spec.audience:
            assert spec.audience.definition != "All Users"

    def test_price_drop_guardrails_not_kpis(self, result_price_drop):
        """Guardrails must not contain KPI types."""
        kpi_names = {"click_rate", "open_rate", "conversion_rate", "attach_rate", "revenue"}
        for g in result_price_drop.artifacts.guardrails:
            assert g.type.value not in kpi_names, f"KPI in guardrail: {g.type.value}"

    def test_price_drop_decision_records_count(self, result_price_drop):
        """At least 6 decision records per campaign."""
        assert len(result_price_drop.artifacts.decision_record_ids) >= 6

    def test_price_drop_hold_language_only_if_confirmed(self, result_price_drop):
        """No hold language in creatives when inventory hold not confirmed."""
        hold_phrases = ["held a spot", "reserved for you", "guaranteed hold", "we're holding"]
        for creative in result_price_drop.artifacts.creatives:
            all_copy = []
            if creative.push:
                all_copy.extend(creative.push.title_variants + creative.push.body_variants)
            if creative.email:
                all_copy.extend(creative.email.subject_variants)
                if creative.email.body_outline:
                    all_copy.append(creative.email.body_outline)

            spec = result_price_drop.artifacts.campaign_spec
            hold_confirmed = spec.offer.hold_confirmed if spec.offer else None

            for copy in all_copy:
                for phrase in hold_phrases:
                    if phrase in copy.lower():
                        assert hold_confirmed, f"Hold phrase '{phrase}' used but hold not confirmed"

    def test_price_drop_evaluation_report_present(self, result_price_drop):
        """Evaluation report must be present."""
        assert result_price_drop.artifacts.evaluation_report is not None

    def test_price_drop_run_dir_created(self, result_price_drop):
        """Run directory must be created."""
        run_dir = Path(result_price_drop.run_dir)
        assert run_dir.exists(), f"Run dir not found: {run_dir}"
        assert (run_dir / "campaign_spec.json").exists()
        assert (run_dir / "creatives.json").exists()
        assert (run_dir / "evaluation_report.json").exists()

    # --- Experiences Add-On --------------------------------------------------

    def test_experiences_no_error(self, result_experiences):
        assert result_experiences.error is None

    def test_experiences_has_in_app(self, result_experiences):
        """In-app channel must be present when brief includes it."""
        spec = result_experiences.artifacts.campaign_spec
        channels = {c.channel for c in spec.channels if c.channel}
        assert Channel.IN_APP in channels, "in_app channel must be present per brief"

    def test_experiences_has_push(self, result_experiences):
        spec = result_experiences.artifacts.campaign_spec
        channels = {c.channel for c in spec.channels if c.channel}
        assert Channel.PUSH in channels

    def test_experiences_inapp_before_push(self, result_experiences):
        """In-app first, push second."""
        spec = result_experiences.artifacts.campaign_spec
        inapp = next((c for c in spec.channels if c.channel == Channel.IN_APP), None)
        push = next((c for c in spec.channels if c.channel == Channel.PUSH), None)
        if inapp and push:
            assert inapp.order < push.order

    def test_experiences_hotels_lob(self, result_experiences):
        """Hotels LOB preserved from brief."""
        spec = result_experiences.artifacts.campaign_spec
        assert "hotels" in spec.trigger_lobs or "experiences" in spec.trigger_lobs

    def test_experiences_no_email_ids(self, result_experiences):
        spec_json = result_experiences.artifacts.campaign_spec.model_dump_json()
        assert not _find_emails(spec_json)

    def test_experiences_audience_not_all_users(self, result_experiences):
        spec = result_experiences.artifacts.campaign_spec
        if spec.audience:
            assert spec.audience.definition != "All Users"

    def test_experiences_decision_records_count(self, result_experiences):
        assert len(result_experiences.artifacts.decision_record_ids) >= 6

    # --- Payment Rescue ------------------------------------------------------

    def test_rescue_no_error(self, result_rescue):
        assert result_rescue.error is None

    def test_rescue_has_push_and_email(self, result_rescue):
        spec = result_rescue.artifacts.campaign_spec
        channels = {c.channel for c in spec.channels if c.channel}
        assert Channel.PUSH in channels
        assert Channel.EMAIL in channels

    def test_rescue_push_before_email(self, result_rescue):
        spec = result_rescue.artifacts.campaign_spec
        push = next((c for c in spec.channels if c.channel == Channel.PUSH), None)
        email = next((c for c in spec.channels if c.channel == Channel.EMAIL), None)
        if push and email:
            assert push.order < email.order

    def test_rescue_audience_excludes_converted(self, result_rescue):
        """Rescue campaign must exclude already-converted users."""
        spec = result_rescue.artifacts.campaign_spec
        if spec.audience:
            assert "exclude:already_converted" in spec.audience.exclude_criteria

    def test_rescue_no_email_ids(self, result_rescue):
        spec_json = result_rescue.artifacts.campaign_spec.model_dump_json()
        assert not _find_emails(spec_json)

    def test_rescue_decision_records_count(self, result_rescue):
        assert len(result_rescue.artifacts.decision_record_ids) >= 6

    # --- Reproducibility (same brief → same JSON) ----------------------------

    def test_reproducibility_price_drop(self):
        """Same brief + same seed → same campaign_spec JSON."""
        r1 = run_marketer(BRIEF_PRICE_DROP, seed=42, simulate=True)
        r2 = run_marketer(BRIEF_PRICE_DROP, seed=42, simulate=True)

        spec1 = r1.artifacts.campaign_spec.model_dump(mode="json")
        spec2 = r2.artifacts.campaign_spec.model_dump(mode="json")

        # Exclude volatile fields: campaign_id (uuid), timestamps, run_id
        for key in ("campaign_id", "meta"):
            spec1.pop(key, None)
            spec2.pop(key, None)

        assert spec1 == spec2, "Same brief must produce same spec (excluding IDs)"

    def test_reproducibility_simulation(self):
        """Same seed produces identical simulated outcomes."""
        r1 = run_marketer(BRIEF_EXPERIENCES, seed=99, simulate=True)
        r2 = run_marketer(BRIEF_EXPERIENCES, seed=99, simulate=True)

        outcomes1 = [
            {"channel": o.channel, "simulated_ctr": o.simulated_ctr}
            for o in (
                r1.artifacts.evaluation_report.simulated_outcomes
                if r1.artifacts.evaluation_report
                else []
            )
        ]
        outcomes2 = [
            {"channel": o.channel, "simulated_ctr": o.simulated_ctr}
            for o in (
                r2.artifacts.evaluation_report.simulated_outcomes
                if r2.artifacts.evaluation_report
                else []
            )
        ]
        assert outcomes1 == outcomes2, "Simulation must be deterministic with same seed"

    # --- FLIGHTS + HOTELS combined ------------------------------------------

    def test_flights_and_hotels_combined(self):
        """When brief mentions flights and hotels, both LOBs preserved."""
        brief = (
            "Campaign for users who searched flights AND hotels to Goa. "
            "Push + email. KPI: conversion rate."
        )
        result = run_marketer(brief, seed=42, simulate=False)
        spec = result.artifacts.campaign_spec
        lobs = [item.lower() for item in spec.trigger_lobs]
        assert "flights" in lobs, "flights LOB missing"
        assert "hotels" in lobs, "hotels LOB missing"
