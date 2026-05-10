"""Tests for canonical TripSpec translation."""

from __future__ import annotations

from brain.travel.trip_spec import TripSpecTranslator


def test_translate_tripspec_with_constraints_and_budget():
    translator = TripSpecTranslator()
    spec = translator.translate(
        query="plan for 2 adults, no early flights, refundable only, budget INR 55000",
        origin="BLR",
        destination="GOI",
        date_start="2026-03-21",
        date_end="2026-03-24",
        min_hotel_stars=4,
        user_preferences={"seat_class": "economy"},
    )
    payload = spec.to_dict()
    assert payload["origin"] == "BLR"
    assert payload["destination"] == "GOI"
    assert payload["pax"]["adults"] == 2
    assert payload["budget"]["total"] == 55000
    assert "no_early_morning_departure" in payload["hard"]
    assert payload["preferences"]["hotel_rating_min"] == 4.0
    assert payload["preferences"]["seat_class"] == "economy"
