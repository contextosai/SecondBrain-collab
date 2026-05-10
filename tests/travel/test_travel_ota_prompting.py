"""Tests for OTA prompt telemetry/trust-boundary utilities."""

from __future__ import annotations

from brain.travel.ota.models import (
    IntentAction,
    JourneyStage,
    RoutingIntent,
    TripSpec,
)
from brain.travel.ota.prompting import (
    TravelPromptMode,
    TravelPromptRuntime,
    build_prompt_report,
    build_travel_meta_prompt,
    build_trusted_untrusted_envelope,
    evaluate_context_budget,
)


def test_build_trusted_untrusted_envelope_contains_expected_blocks() -> None:
    runtime = TravelPromptRuntime(
        run_id="travel_ota_123",
        user_id="alice",
        locale="en-IN",
        timezone="Asia/Kolkata",
        stage="booking_payment",
        max_prompt_tokens=8000,
    )
    envelope = build_trusted_untrusted_envelope(query="book flight", runtime=runtime)
    assert envelope["trusted_payload"]["schema"] == "secondbrain.travel.inbound.v1"
    assert envelope["untrusted_payload"]["query"] == "book flight"
    assert "[Trusted inbound metadata]" in envelope["trusted_block"]
    assert "[Untrusted user request]" in envelope["untrusted_block"]


def test_build_travel_meta_prompt_reports_sections() -> None:
    runtime = TravelPromptRuntime(
        run_id="travel_ota_123",
        user_id="alice",
        locale="en-IN",
        timezone="Asia/Kolkata",
        stage="shopping_compare",
        max_prompt_tokens=8000,
    )
    intent = RoutingIntent(
        lob="flights",
        stage=JourneyStage.SHOPPING,
        action=IntentAction.SEARCH,
        confidence=0.9,
        reason="test",
    )
    prompt, sections = build_travel_meta_prompt(
        query="find flights del to goi",
        trip_spec=TripSpec(),
        intents=[intent],
        runtime=runtime,
        mode=TravelPromptMode.FULL,
        tool_names=["search_flights"],
    )
    report = build_prompt_report(
        prompt=prompt,
        sections=sections,
        mode=TravelPromptMode.FULL,
        tool_names=["search_flights"],
        max_tokens=8000,
    )
    assert report["mode"] == "full"
    assert report["totals"]["chars"] > 0
    assert report["sections"]
    assert report["context_guard"]["should_block"] is False


def test_evaluate_context_budget_warn_and_block() -> None:
    ok = evaluate_context_budget(total_tokens=100, max_tokens=1000)
    warn = evaluate_context_budget(total_tokens=800, max_tokens=1000)
    block = evaluate_context_budget(total_tokens=980, max_tokens=1000)
    assert ok["should_warn"] is False
    assert warn["should_warn"] is True
    assert block["should_block"] is True
