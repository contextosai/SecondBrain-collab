"""Tests for the unified travel scoring module."""

from __future__ import annotations

from types import SimpleNamespace


from brain.travel.scoring import (
    _amenity_bonus,
    score_hotel,
    score_flight,
    hotel_row,
    flight_row,
)


def _hotel(stars=3, total_price=5000, refundable=True, amenities=None):
    return SimpleNamespace(
        hotel_id="h1",
        name="Test Hotel",
        location="Goa",
        stars=stars,
        currency="INR",
        total_price=total_price,
        price_per_night=total_price,
        refundable=refundable,
        amenities=frozenset(amenities or []),
        source="mock",
    )


def _flight(price=5000, stops=0, refundable=True):
    return SimpleNamespace(
        flight_id="f1",
        airline="IndiGo",
        origin="DEL",
        destination="GOI",
        departure="2026-12-20 08:00",
        arrival="2026-12-20 10:00",
        duration_minutes=120,
        stops=stops,
        seat_class="economy",
        price=price,
        currency="INR",
        refundable=refundable,
    )


class TestAmenityBonus:
    def test_family_pool_match(self):
        bonus = _amenity_bonus(["pool", "restaurant"], "family")
        assert bonus > 0

    def test_business_wifi_match(self):
        bonus = _amenity_bonus(["free_wifi", "gym"], "business")
        assert bonus > 0

    def test_no_match_returns_zero(self):
        bonus = _amenity_bonus(["parking"], "family")
        assert bonus == 0.0

    def test_unknown_profile_returns_zero(self):
        bonus = _amenity_bonus(["pool", "wifi"], "unknown_profile")
        assert bonus == 0.0

    def test_budget_profile_returns_zero(self):
        bonus = _amenity_bonus(["pool", "spa"], "budget")
        assert bonus == 0.0

    def test_empty_amenities_returns_zero(self):
        bonus = _amenity_bonus([], "family")
        assert bonus == 0.0

    def test_multiple_matches_capped_at_0_15(self):
        bonus = _amenity_bonus(
            ["pool", "kids_club", "family_room", "playground", "children"], "family"
        )
        assert bonus <= 0.15


class TestScoreHotel:
    def test_score_is_between_0_and_1(self):
        h = _hotel(stars=4, total_price=3000, refundable=True)
        s = score_hotel(h, budget=10000)
        assert 0.0 <= s <= 1.0

    def test_higher_stars_scores_higher(self):
        h3 = _hotel(stars=3, total_price=3000)
        h5 = _hotel(stars=5, total_price=3000)
        assert score_hotel(h5, budget=10000) > score_hotel(h3, budget=10000)

    def test_refundable_scores_higher(self):
        h_ref = _hotel(stars=4, total_price=3000, refundable=True)
        h_non = _hotel(stars=4, total_price=3000, refundable=False)
        assert score_hotel(h_ref, budget=10000) > score_hotel(h_non, budget=10000)

    def test_cheaper_hotel_scores_higher_on_budget(self):
        h_cheap = _hotel(stars=3, total_price=2000)
        h_pricey = _hotel(stars=3, total_price=8000)
        assert score_hotel(h_cheap, budget=10000) > score_hotel(h_pricey, budget=10000)

    def test_amenity_bonus_increases_score(self):
        h_plain = _hotel(stars=3, amenities=[])
        h_pool = _hotel(stars=3, amenities=["pool"])
        s_plain = score_hotel(h_plain, budget=10000, traveler_profile="family")
        s_pool = score_hotel(h_pool, budget=10000, traveler_profile="family")
        assert s_pool > s_plain

    def test_no_budget_uses_neutral(self):
        h = _hotel(stars=4)
        s = score_hotel(h, budget=0)
        assert 0.0 < s < 1.0


class TestScoreFlight:
    def test_score_is_between_0_and_1(self):
        f = _flight(price=5000, stops=0, refundable=True)
        s = score_flight(f, max_price=10000)
        assert 0.0 <= s <= 1.0

    def test_nonstop_scores_higher_than_one_stop(self):
        f_direct = _flight(price=5000, stops=0)
        f_stop = _flight(price=5000, stops=1)
        assert score_flight(f_direct, max_price=10000) > score_flight(f_stop, max_price=10000)

    def test_cheaper_scores_higher(self):
        f_cheap = _flight(price=3000, stops=0)
        f_pricey = _flight(price=9000, stops=0)
        assert score_flight(f_cheap, max_price=10000) > score_flight(f_pricey, max_price=10000)

    def test_refundable_gets_bonus(self):
        f_ref = _flight(price=5000, stops=0, refundable=True)
        f_non = _flight(price=5000, stops=0, refundable=False)
        assert score_flight(f_ref, max_price=10000) > score_flight(f_non, max_price=10000)


class TestHotelRow:
    def test_returns_expected_keys(self):
        h = _hotel(stars=4, total_price=4000, refundable=True, amenities=["pool"])
        row = hotel_row(h, budget=10000, traveler_profile="family")
        assert "hotel_id" in row
        assert "overall_score" in row
        assert "amenity_profile_bonus" in row
        assert "rationale" in row

    def test_amenity_profile_bonus_positive_for_family_with_pool(self):
        h = _hotel(stars=3, amenities=["pool", "kids_club"])
        row = hotel_row(h, budget=10000, traveler_profile="family")
        assert row["amenity_profile_bonus"] > 0


class TestFlightRow:
    def test_returns_expected_keys(self):
        f = _flight(price=5000, stops=0, refundable=True)
        row = flight_row(f, max_price=10000)
        assert "flight_id" in row
        assert "overall_score" in row
        assert "rationale" in row
