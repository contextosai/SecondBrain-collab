"""Travel intent routing coverage for the canonical INTENT_CASES matrix.

Tests are split by concern so a single failing assertion is easy to locate:

* ``test_lob_detected``         – primary LOB keyword is correctly resolved.
* ``test_stage_detected``       – journey stage signal is correctly resolved.
* ``test_multi_intent_lobs``    – ≥2 expected LOBs appear for compound queries.
* ``test_clarification_generated`` – router emits ≥1 clarification question.
* ``test_support_or_postbooking``  – refund/cancel/disruption queries land on
                                     SUPPORT or POST_BOOKING stage.
"""

from __future__ import annotations

import pytest

from brain.travel.ota.intent_router import TravelIntentRouter
from brain.travel.ota.models import JourneyStage, TravelLob

# ── Canonical test matrix (source of truth) ───────────────────────────────────

INTENT_CASES = [
    # -------------------------
    # FLIGHTS — inspiration/shopping/booking/post-booking/support
    # -------------------------
    (
        "Cheap flight Delhi to Goa next Friday evening, return Sunday night",
        "flights.search_compare",
    ),
    ("BOM to BLR tomorrow morning, non-stop only, 1 checked bag", "flights.search_compare"),
    ("Flight to Dubai in first week of April, flexible dates +-2 days", "flights.search_compare"),
    (
        "Multi-city: Delhi to Bangkok 12 May, Bangkok to Phuket 16 May, Phuket to Delhi 20 May",
        "flights.search_compare",
    ),
    ("Book the cheapest refundable option for 2 adults DEL to IXC on 3 Mar", "flights.book"),
    (
        "I want business class BLR to SFO in May, one stop ok, max layover 3 hours",
        "flights.search_compare",
    ),
    ("My flight is cancelled, what are my options?", "support.disruption"),
    ("Reschedule my flight to one day later, same route", "flights.change"),
    ("Cancel my flight and tell me refund timeline", "flights.cancel_refund"),
    ("Web check-in link for Indigo PNR ABC123", "flights.post_booking_help"),
    # -------------------------
    # HOTELS / HOMESTAYS
    # -------------------------
    (
        "Hotels in South Goa for 2 nights, couple, near beach, breakfast included",
        "hotels.search_compare",
    ),
    ("Find a villa in Lonavala for 10 people, 2 nights, with pool", "hotels.search_compare"),
    ("3-star hotels near Mumbai airport, late check-in 1am", "hotels.search_compare"),
    ("Book the best value hotel from these options", "hotels.book"),
    ("Change my hotel dates by +1 day, same property", "hotels.change"),
    ("Cancel my hotel booking, is it free cancellation?", "hotels.cancel_refund"),
    ("Need hotel invoice with GST for office", "hotels.post_booking_help"),
    # -------------------------
    # PACKAGES (flight+hotel+itinerary)
    # -------------------------
    (
        "Plan a 5D/4N Kashmir family trip in April with flights + hotel + sightseeing",
        "packages.plan",
    ),
    ("Compare 2 Goa packages for honeymoon: luxury vs budget", "packages.compare"),
    ("Create a Kerala itinerary: Munnar + Alleppey + Kochi, include transfers", "packages.plan"),
    ("Book a package for Bali, mid budget, 7 nights, vegetarian friendly", "packages.book"),
    # -------------------------
    # TRAINS
    # -------------------------
    ("Check PNR status 1234567890", "trains.pnr_status"),
    ("Train from Delhi to Jaipur tomorrow morning, AC chair car", "trains.search_compare"),
    ("Tatkal booking guidance for NDLS to LKO", "trains.booking_help"),
    ("Cancel train ticket and refund rules", "trains.cancel_refund_help"),
    # -------------------------
    # BUSES
    # -------------------------
    ("Volvo bus Bangalore to Ooty tonight, lower berth", "buses.search_compare"),
    ("Bus from Pune to Goa, boarding point Wakad, drop Mapusa", "buses.search_compare"),
    ("Cancel my bus ticket, refund policy?", "buses.cancel_refund"),
    # -------------------------
    # CABS
    # -------------------------
    ("Cab from Delhi airport to Gurgaon at 1am, 3 bags", "cabs.book"),
    ("Outstation cab Chandigarh to Dharamshala tomorrow, SUV", "cabs.book"),
    ("Hourly cab in Mumbai for 6 hours, 2 stops", "cabs.book"),
    ("Change pickup time by 30 minutes", "cabs.change"),
    # -------------------------
    # ACTIVITIES / ATTRACTIONS
    # -------------------------
    ("Things to do in Singapore for 3 days with kids", "activities.discover"),
    ("Book tickets for Eiffel Tower for 2 adults on 10 April 3pm", "activities.book"),
    ("Add 2 adventure activities in Rishikesh for a weekend itinerary", "activities.bundle"),
    # -------------------------
    # VISA
    # -------------------------
    ("Do Indians need visa for Thailand right now? checklist + timeline", "visa.requirements"),
    ("Schengen visa documents for Indian passport, travel in June", "visa.requirements"),
    ("Track my visa application status", "visa.status"),
    ("Visa on arrival vs e-visa for Vietnam, what's better?", "visa.compare"),
    # -------------------------
    # FOREX / CURRENCY
    # -------------------------
    ("Best way to carry money to Japan: forex card vs cash", "forex.advice"),
    ("What's today's USD to INR rate and forex card charges?", "forex.rate_quote"),
    ("Order forex card for 1000 EUR, how long does it take?", "forex.order"),
    # -------------------------
    # INSURANCE
    # -------------------------
    ("Travel insurance for 60-year parents going to USA for 20 days", "insurance.recommend"),
    ("What does travel insurance cover for flight cancellation?", "insurance.coverage_help"),
    ("How to claim travel insurance for lost baggage?", "insurance.claim_help"),
    # -------------------------
    # CRUISE
    # -------------------------
    ("Cruise options from Mumbai to Lakshadweep, 4-5 nights", "cruise.search_compare"),
    ("Explain cabin types and what's included in a cruise fare", "cruise.explain"),
    ("Book a family cruise, mid budget, vegetarian meals needed", "cruise.book"),
    # -------------------------
    # MULTI-INTENT (router must split)
    # -------------------------
    ("Plan Goa weekend: flights + hotel near Baga + 2 activities", "multi_intent"),
    ("Dubai trip: visa requirements + flights + hotel in Deira", "multi_intent"),
    ("I have booking, need to change flight and extend hotel by 1 day", "multi_intent"),
    ("Honeymoon in Bali: package compare + insurance + forex advice", "multi_intent"),
    # -------------------------
    # SUPPORT / CX (non-LOB-specific)
    # -------------------------
    ("I was charged twice, what do I do?", "support.payment_issue"),
    ("My refund is pending for 15 days", "support.refund_issue"),
    ("How do I talk to a human agent?", "support.escalation"),
    ("I entered wrong name in booking, can it be fixed?", "support.name_change_help"),
    # -------------------------
    # AMBIGUOUS / NEEDS CLARIFICATION
    # -------------------------
    ("Book me a ticket to Bangalore", "needs_clarification"),
    ("Hotel for next weekend", "needs_clarification"),
    ("Plan my trip to mountains in March, cheap", "needs_clarification"),
]


# ── Parametrize tables ────────────────────────────────────────────────────────
# Each table is derived from INTENT_CASES and annotated with xfail where the
# router has a known gap.  xfail(strict=False) lets the suite report XPASS if
# the router is later improved, without turning it into a build error.

_LOB_CASES = [
    # --- FLIGHTS ---
    ("Cheap flight Delhi to Goa next Friday evening, return Sunday night", TravelLob.FLIGHTS),
    ("BOM to BLR tomorrow morning, non-stop only, 1 checked bag", TravelLob.FLIGHTS),
    (
        "Multi-city: Delhi to Bangkok 12 May, Bangkok to Phuket 16 May, Phuket to Delhi 20 May",
        TravelLob.FLIGHTS,
    ),
    ("Book the cheapest refundable option for 2 adults DEL to IXC on 3 Mar", TravelLob.FLIGHTS),
    ("Flight to Dubai in first week of April, flexible dates +-2 days", TravelLob.FLIGHTS),
    (
        "I want business class BLR to SFO in May, one stop ok, max layover 3 hours",
        TravelLob.FLIGHTS,
    ),
    ("My flight is cancelled, what are my options?", TravelLob.FLIGHTS),
    ("Reschedule my flight to one day later, same route", TravelLob.FLIGHTS),
    ("Cancel my flight and tell me refund timeline", TravelLob.FLIGHTS),
    ("Web check-in link for Indigo PNR ABC123", TravelLob.FLIGHTS),
    # --- HOTELS ---
    ("Hotels in South Goa for 2 nights, couple, near beach, breakfast included", TravelLob.HOTELS),
    ("Find a villa in Lonavala for 10 people, 2 nights, with pool", TravelLob.HOTELS),
    ("3-star hotels near Mumbai airport, late check-in 1am", TravelLob.HOTELS),
    ("Book the best value hotel from these options", TravelLob.HOTELS),
    ("Change my hotel dates by +1 day, same property", TravelLob.HOTELS),
    ("Cancel my hotel booking, is it free cancellation?", TravelLob.HOTELS),
    ("Need hotel invoice with GST for office", TravelLob.HOTELS),
    # --- PACKAGES ---
    (
        "Plan a 5D/4N Kashmir family trip in April with flights + hotel + sightseeing",
        TravelLob.PACKAGES,
    ),
    ("Compare 2 Goa packages for honeymoon: luxury vs budget", TravelLob.PACKAGES),
    ("Create a Kerala itinerary: Munnar + Alleppey + Kochi, include transfers", TravelLob.PACKAGES),
    ("Book a package for Bali, mid budget, 7 nights, vegetarian friendly", TravelLob.PACKAGES),
    ("Honeymoon in Bali: package compare + insurance + forex advice", TravelLob.PACKAGES),
    # --- TRAINS ---
    ("Check PNR status 1234567890", TravelLob.TRAINS),
    ("Train from Delhi to Jaipur tomorrow morning, AC chair car", TravelLob.TRAINS),
    ("Tatkal booking guidance for NDLS to LKO", TravelLob.TRAINS),
    ("Cancel train ticket and refund rules", TravelLob.TRAINS),
    # --- BUSES ---
    ("Volvo bus Bangalore to Ooty tonight, lower berth", TravelLob.BUSES),
    ("Bus from Pune to Goa, boarding point Wakad, drop Mapusa", TravelLob.BUSES),
    ("Cancel my bus ticket, refund policy?", TravelLob.BUSES),
    # --- CABS ---
    ("Cab from Delhi airport to Gurgaon at 1am, 3 bags", TravelLob.CABS),
    ("Outstation cab Chandigarh to Dharamshala tomorrow, SUV", TravelLob.CABS),
    ("Hourly cab in Mumbai for 6 hours, 2 stops", TravelLob.CABS),
    ("Change pickup time by 30 minutes", TravelLob.CABS),
    # --- ACTIVITIES ---
    ("Things to do in Singapore for 3 days with kids", TravelLob.ACTIVITIES),
    ("Book tickets for Eiffel Tower for 2 adults on 10 April 3pm", TravelLob.ACTIVITIES),
    ("Add 2 adventure activities in Rishikesh for a weekend itinerary", TravelLob.ACTIVITIES),
    # --- VISA ---
    ("Do Indians need visa for Thailand right now? checklist + timeline", TravelLob.VISA),
    ("Schengen visa documents for Indian passport, travel in June", TravelLob.VISA),
    ("Track my visa application status", TravelLob.VISA),
    ("Visa on arrival vs e-visa for Vietnam, what's better?", TravelLob.VISA),
    # --- FOREX ---
    ("Best way to carry money to Japan: forex card vs cash", TravelLob.FOREX),
    ("What's today's USD to INR rate and forex card charges?", TravelLob.FOREX),
    ("Order forex card for 1000 EUR, how long does it take?", TravelLob.FOREX),
    # --- INSURANCE ---
    ("Travel insurance for 60-year parents going to USA for 20 days", TravelLob.INSURANCE),
    ("What does travel insurance cover for flight cancellation?", TravelLob.INSURANCE),
    ("How to claim travel insurance for lost baggage?", TravelLob.INSURANCE),
    # --- CRUISE ---
    ("Cruise options from Mumbai to Lakshadweep, 4-5 nights", TravelLob.CRUISE),
    ("Explain cabin types and what's included in a cruise fare", TravelLob.CRUISE),
    ("Book a family cruise, mid budget, vegetarian meals needed", TravelLob.CRUISE),
]

_STAGE_CASES = [
    # SHOPPING — no booking/post-booking/support signal
    ("Cheap flight Delhi to Goa next Friday evening, return Sunday night", JourneyStage.SHOPPING),
    (
        "Hotels in South Goa for 2 nights, couple, near beach, breakfast included",
        JourneyStage.SHOPPING,
    ),
    ("Train from Delhi to Jaipur tomorrow morning, AC chair car", JourneyStage.SHOPPING),
    ("Things to do in Singapore for 3 days with kids", JourneyStage.SHOPPING),
    ("Do Indians need visa for Thailand right now? checklist + timeline", JourneyStage.SHOPPING),
    ("Best way to carry money to Japan: forex card vs cash", JourneyStage.SHOPPING),
    ("Travel insurance for 60-year parents going to USA for 20 days", JourneyStage.SHOPPING),
    ("Cruise options from Mumbai to Lakshadweep, 4-5 nights", JourneyStage.SHOPPING),
    ("Compare 2 Goa packages for honeymoon: luxury vs budget", JourneyStage.SHOPPING),
    ("Volvo bus Bangalore to Ooty tonight, lower berth", JourneyStage.SHOPPING),
    ("Cab from Delhi airport to Gurgaon at 1am, 3 bags", JourneyStage.SHOPPING),
    # BOOKING — keyword: "book", "order", "buy"
    ("Book the best value hotel from these options", JourneyStage.BOOKING),
    ("Book a package for Bali, mid budget, 7 nights, vegetarian friendly", JourneyStage.BOOKING),
    ("Book tickets for Eiffel Tower for 2 adults on 10 April 3pm", JourneyStage.BOOKING),
    ("Order forex card for 1000 EUR, how long does it take?", JourneyStage.BOOKING),
    ("Book a family cruise, mid budget, vegetarian meals needed", JourneyStage.BOOKING),
    ("Tatkal booking guidance for NDLS to LKO", JourneyStage.BOOKING),
    # POST_BOOKING — keyword: "reschedule", "change", "track", "status"
    ("Reschedule my flight to one day later, same route", JourneyStage.POST_BOOKING),
    ("Change my hotel dates by +1 day, same property", JourneyStage.POST_BOOKING),
    ("Track my visa application status", JourneyStage.POST_BOOKING),
    # SUPPORT — keyword: "cancelled", "disruption", "refund", "missed"
    ("My flight is cancelled, what are my options?", JourneyStage.SUPPORT),
    ("My refund is pending for 15 days", JourneyStage.SUPPORT),
]

# For cancel+refund queries the stage is SUPPORT (takes precedence over POST_BOOKING).
_CANCEL_REFUND_SUPPORT_CASES = [
    "Cancel my flight and tell me refund timeline",
    "Cancel my hotel booking, is it free cancellation?",
    "Cancel train ticket and refund rules",
    "Cancel my bus ticket, refund policy?",
]

_MULTI_INTENT_CASES = [
    # (query, min_intents, lobs_that_must_all_appear)
    (
        "Plan Goa weekend: flights + hotel near Baga + 2 activities",
        3,
        {TravelLob.FLIGHTS, TravelLob.HOTELS, TravelLob.ACTIVITIES},
    ),
    (
        "Dubai trip: visa requirements + flights + hotel in Deira",
        3,
        {TravelLob.VISA, TravelLob.FLIGHTS, TravelLob.HOTELS},
    ),
    (
        "I have booking, need to change flight and extend hotel by 1 day",
        2,
        {TravelLob.FLIGHTS, TravelLob.HOTELS},
    ),
    (
        "Honeymoon in Bali: package compare + insurance + forex advice",
        3,
        {TravelLob.PACKAGES, TravelLob.INSURANCE, TravelLob.FOREX},
    ),
]

_CLARIFICATION_CASES = [
    # Ambiguous or incomplete: router must generate ≥1 clarification question.
    "Book me a ticket to Bangalore",  # missing origin
    "Hotel for next weekend",  # missing location
    "Plan my trip to mountains in March, cheap",  # vague LOB, no date
    "How do I talk to a human agent?",  # no travel context
    "I entered wrong name in booking, can it be fixed?",  # no LOB context
    "I was charged twice, what do I do?",  # no travel LOB signal
]


# ── Test functions ────────────────────────────────────────────────────────────

_router = TravelIntentRouter()


@pytest.mark.parametrize(("query", "expected_lob"), _LOB_CASES)
def test_lob_detected(query: str, expected_lob: TravelLob) -> None:
    """Primary LOB in result.intents[0] matches the expected line of business."""
    result = _router.route(query)
    assert result.intents, f"No intents returned for: {query!r}"
    detected = result.intents[0].lob
    assert detected == expected_lob, (
        f"query={query!r}\n  expected LOB={expected_lob.value}\n  got LOB={detected.value}"
    )


@pytest.mark.parametrize(("query", "expected_stage"), _STAGE_CASES)
def test_stage_detected(query: str, expected_stage: JourneyStage) -> None:
    """Journey stage in routing result matches the expected stage."""
    result = _router.route(query)
    assert result.stage == expected_stage, (
        f"query={query!r}\n  expected stage={expected_stage.value}\n  got={result.stage.value}"
    )


@pytest.mark.parametrize("query", _CANCEL_REFUND_SUPPORT_CASES)
def test_cancel_refund_reaches_support_or_postbooking(query: str) -> None:
    """Cancel/refund queries reach SUPPORT or POST_BOOKING stage."""
    result = _router.route(query)
    assert result.stage in {JourneyStage.SUPPORT, JourneyStage.POST_BOOKING}, (
        f"query={query!r}\n  expected SUPPORT or POST_BOOKING, got {result.stage.value}"
    )


@pytest.mark.parametrize(("query", "min_intents", "required_lobs"), _MULTI_INTENT_CASES)
def test_multi_intent_lobs(query: str, min_intents: int, required_lobs: set[TravelLob]) -> None:
    """Compound queries produce ≥min_intents intents, all required LOBs present."""
    result = _router.route(query)
    detected_lobs = {intent.lob for intent in result.intents}
    assert len(result.intents) >= min_intents, (
        f"query={query!r}\n  expected ≥{min_intents} intents, got {len(result.intents)}: {detected_lobs}"  # noqa: E501
    )
    missing = required_lobs - detected_lobs
    assert not missing, (
        f"query={query!r}\n  LOBs not detected: {[lob.value for lob in missing]}\n  detected: {[lob.value for lob in detected_lobs]}"  # noqa: E501
    )


@pytest.mark.parametrize("query", _CLARIFICATION_CASES)
def test_clarification_generated(query: str) -> None:
    """Ambiguous or incomplete queries produce at least one clarification question."""
    result = _router.route(query)
    assert result.clarification_questions, (
        f"query={query!r}: expected ≥1 clarification question, got none"
    )
