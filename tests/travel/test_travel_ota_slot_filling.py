"""Slot filling and normalization regression tests for OTA trip extraction."""

from __future__ import annotations

import pytest

from brain.travel.ota.normalization import parse_trip_spec


@pytest.mark.parametrize(
    ("query", "locale", "expected_missing", "expected_origin", "expected_destination"),
    [
        ("flight from DEL to GOI on 2026-04-10", "en-IN", [], "DEL", "GOI"),
        ("book hotel in goa", "en-IN", ["travel_legs"], "", ""),
        ("train from mumbai to pune", "en-IN", ["date"], "Mumbai", "Pune"),
        ("bus from blr to hyd 12/04/2026", "en-IN", [], "BLR", "HYD"),
        ("bus from blr to hyd 04/12/2026", "en-US", [], "BLR", "HYD"),
        ("cab from del to agra tomorrow", "en-IN", ["date"], "DEL", "Agra"),
        ("activities in dubai", "en-IN", ["travel_legs"], "", ""),
        ("visa for japan for indian passport", "en-IN", ["travel_legs"], "", ""),
        ("cruise from singapore 2026-12-01", "en-IN", ["destination"], "", ""),
        ("forex card for europe trip", "en-IN", ["travel_legs"], "", ""),
        ("insurance for 2 adults trip to bali 2026-08-10", "en-IN", ["origin"], "", ""),
        ("round trip from del to bom 2026-06-01 2026-06-05", "en-IN", [], "DEL", "BOM"),
        ("multi city trip from del to jaipur", "en-IN", ["date"], "DEL", "Jaipur"),
        ("open jaw from del to goi", "en-IN", ["date"], "DEL", "GOI"),
        ("this should have been Del(Delhi) to Dhm(Dharamshala)", "en-IN", ["date"], "DEL", "DHM"),
        ("cheap flight del to goi", "en-IN", ["date"], "DEL", "GOI"),
        ("luxury holiday to maldives", "en-IN", ["travel_legs"], "", ""),
        ("flight from ccu to bbi +/- 2 days", "en-IN", [], "CCU", "BBI"),
        ("book flights from nyc to sfo 2026-09-20", "en-US", [], "NYC", "SFO"),
        ("goa weekend", "en-IN", ["origin", "destination"], "", ""),
        ("corporate mybiz booking from del to blr 2026-05-14", "en-IN", [], "DEL", "BLR"),
    ],
)
def test_parse_trip_spec_dialogues(
    query: str,
    locale: str,
    expected_missing: list[str],
    expected_origin: str,
    expected_destination: str,
) -> None:
    spec = parse_trip_spec(query, locale=locale)
    missing = spec.missing_slots()
    for slot in expected_missing:
        assert slot in missing
    if expected_origin:
        assert spec.legs and spec.legs[0].origin == expected_origin
    if expected_destination:
        assert spec.legs and spec.legs[0].destination == expected_destination


def test_parse_trip_spec_budget_keywords() -> None:
    cheap = parse_trip_spec("cheap weekend trip from del to goi")
    luxe = parse_trip_spec("luxury trip from del to goi")
    assert cheap.budget.hard_cap > 0
    assert luxe.budget.hard_cap > cheap.budget.hard_cap


def test_parse_trip_spec_flexible_dates() -> None:
    spec = parse_trip_spec("flight from del to goi +/- 3 days on 2026-03-10")
    assert spec.flexible_dates.flexibility_days == 3
