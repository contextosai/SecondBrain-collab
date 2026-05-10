"""Regression tests for OTA intent routing coverage."""

from __future__ import annotations

import pytest

from brain.travel.ota.intent_router import TravelIntentRouter
from brain.travel.ota.models import IntentAction, JourneyStage, TravelLob


@pytest.mark.parametrize(
    ("query", "expected_lob", "expected_stage"),
    [
        ("find flights from del to goi", TravelLob.FLIGHTS, JourneyStage.SHOPPING),
        ("book flight from del to bom", TravelLob.FLIGHTS, JourneyStage.BOOKING),
        ("cancel my flight booking", TravelLob.FLIGHTS, JourneyStage.POST_BOOKING),
        ("my flight is cancelled help", TravelLob.FLIGHTS, JourneyStage.SUPPORT),
        ("best hotels in goa", TravelLob.HOTELS, JourneyStage.SHOPPING),
        ("book hotel in jaipur", TravelLob.HOTELS, JourneyStage.BOOKING),
        ("change my hotel dates", TravelLob.HOTELS, JourneyStage.POST_BOOKING),
        ("holiday package for kerala", TravelLob.PACKAGES, JourneyStage.SHOPPING),
        ("book honeymoon package", TravelLob.PACKAGES, JourneyStage.BOOKING),
        ("train ticket delhi to mumbai", TravelLob.TRAINS, JourneyStage.SHOPPING),
        ("train pnr status", TravelLob.TRAINS, JourneyStage.POST_BOOKING),
        ("book bus from blr to hyd", TravelLob.BUSES, JourneyStage.BOOKING),
        ("bus boarding point options", TravelLob.BUSES, JourneyStage.SHOPPING),
        ("airport cab in mumbai", TravelLob.CABS, JourneyStage.SHOPPING),
        ("book outstation cab to manali", TravelLob.CABS, JourneyStage.BOOKING),
        ("things to do in goa", TravelLob.ACTIVITIES, JourneyStage.SHOPPING),
        ("book attraction ticket in dubai", TravelLob.ACTIVITIES, JourneyStage.BOOKING),
        ("visa requirement for thailand", TravelLob.VISA, JourneyStage.SHOPPING),
        ("track visa status", TravelLob.VISA, JourneyStage.POST_BOOKING),
        ("best cruise itinerary", TravelLob.CRUISE, JourneyStage.SHOPPING),
        ("book cruise cabin", TravelLob.CRUISE, JourneyStage.BOOKING),
        ("forex card or cash", TravelLob.FOREX, JourneyStage.SHOPPING),
        ("order forex card now", TravelLob.FOREX, JourneyStage.BOOKING),
        ("travel insurance plans", TravelLob.INSURANCE, JourneyStage.SHOPPING),
        ("buy travel insurance", TravelLob.INSURANCE, JourneyStage.BOOKING),
        ("corporate travel policy compliant flights", TravelLob.CORPORATE, JourneyStage.SHOPPING),
        ("mybiz booking with gst invoice", TravelLob.CORPORATE, JourneyStage.BOOKING),
        ("plan weekend getaway ideas", TravelLob.PACKAGES, JourneyStage.INSPIRATION),
        ("compare cheapest flights", TravelLob.FLIGHTS, JourneyStage.SHOPPING),
        ("support needed for missed connection", TravelLob.FLIGHTS, JourneyStage.SUPPORT),
        ("visa and insurance for europe trip", TravelLob.VISA, JourneyStage.SHOPPING),
        ("book flight + hotel + activities", TravelLob.FLIGHTS, JourneyStage.BOOKING),
        ("refund support for cancelled bus", TravelLob.BUSES, JourneyStage.SUPPORT),
    ],
)
def test_router_coverage(query: str, expected_lob: TravelLob, expected_stage: JourneyStage) -> None:
    router = TravelIntentRouter()
    result = router.route(query)
    assert result.intents
    assert result.intents[0].lob == expected_lob
    assert result.stage == expected_stage


def test_router_detects_multi_intent() -> None:
    router = TravelIntentRouter()
    result = router.route("book flight and hotel and add activities for goa")
    lobs = {intent.lob for intent in result.intents}
    assert TravelLob.FLIGHTS in lobs
    assert TravelLob.HOTELS in lobs
    assert TravelLob.ACTIVITIES in lobs
    assert len(result.intents) >= 3


def test_router_route_fallback_prefers_surface_transport() -> None:
    router = TravelIntentRouter()
    result = router.route("plan my travel from gurgaon to dharamshala")
    assert result.intents
    assert result.intents[0].lob == TravelLob.CABS
    lobs = {intent.lob for intent in result.intents}
    assert TravelLob.BUSES in lobs


def test_router_route_fallback_prefers_flights_for_air_signals() -> None:
    router = TravelIntentRouter()
    result = router.route("plan travel from gurgaon to dharamshala via airport flight")
    assert result.intents
    assert result.intents[0].lob == TravelLob.FLIGHTS


def test_router_detects_mixed_case_iata_pairs() -> None:
    router = TravelIntentRouter()
    result = router.route("this should have been del(Delhi) to dhm(Dharamshala)")
    assert result.intents
    assert result.intents[0].lob == TravelLob.FLIGHTS
    assert result.stage == JourneyStage.SHOPPING


def test_router_does_not_treat_refundable_as_refund_support() -> None:
    router = TravelIntentRouter()
    result = router.route("find refundable flights from del to goi on 2026-04-10")
    assert result.stage == JourneyStage.SHOPPING
    assert result.intents[0].action in {IntentAction.SEARCH, IntentAction.COMPARE}


def test_router_does_not_treat_free_cancellation_as_cancel_action() -> None:
    router = TravelIntentRouter()
    result = router.route("show hotels in goa with free cancellation for 2026-04-10")
    assert result.stage == JourneyStage.SHOPPING
    assert result.intents[0].action in {IntentAction.SEARCH, IntentAction.COMPARE}
