"""Tests for SOTA travel toolset additions (optimize, visa, loyalty, packing)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def registry_mock(tmp_path):
    mock = MagicMock()
    mock.settings.paths.db_path = tmp_path / "test.db"
    return mock


# ---------------------------------------------------------------------------
# travel_optimize_itinerary
# ---------------------------------------------------------------------------


class TestOptimizeItinerary:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.travel import _optimize_itinerary

        return _optimize_itinerary(registry, kwargs)

    def test_basic(self, registry_mock):
        result = self._call(
            registry_mock, cities=["Delhi", "Mumbai", "Kolkata", "Chennai", "Bangalore"]
        )
        assert "optimized_order" in result
        assert len(result["optimized_order"]) == 5
        assert result["optimized_order"][0] == "Delhi"  # fixed_start

    def test_returns_scores(self, registry_mock):
        result = self._call(registry_mock, cities=["A", "B", "C", "D", "E", "F"])
        assert "optimized_score" in result
        assert "original_score" in result
        assert "improvement_pct" in result

    def test_too_few_cities(self, registry_mock):
        result = self._call(registry_mock, cities=["Delhi", "Mumbai"])
        assert "error" in result

    def test_no_cities(self, registry_mock):
        result = self._call(registry_mock, cities=[])
        assert "error" in result


# ---------------------------------------------------------------------------
# travel_visa_requirements
# ---------------------------------------------------------------------------


class TestVisaRequirements:
    def _call(self, **kwargs):
        from brain.agent.toolsets.travel import _visa_requirements

        return _visa_requirements(kwargs)

    def test_known_pair(self):
        result = self._call(destination_country="US", nationality="IN")
        assert result["visa_required"] is True
        assert "passport" in result["documents_needed"]

    def test_visa_free(self):
        result = self._call(destination_country="SG", nationality="IN")
        assert result["visa_required"] is False

    def test_unknown_pair(self):
        result = self._call(destination_country="ZZ", nationality="IN")
        assert result["visa_required"] is None
        assert "note" in result

    def test_missing_destination(self):
        result = self._call()
        assert "error" in result

    def test_alias(self):
        result = self._call(destination_country="USA", nationality="INDIA")
        assert result["destination"] == "US"
        assert result["nationality"] == "IN"


# ---------------------------------------------------------------------------
# travel_loyalty_tracker
# ---------------------------------------------------------------------------


class TestLoyaltyTracker:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.travel import _loyalty_tracker

        return _loyalty_tracker(registry, kwargs)

    def test_add_and_status(self, registry_mock):
        self._call(
            registry_mock,
            action="add_program",
            program="Flying Returns",
            tier="Gold",
            member_id="FR123",
        )
        result = self._call(registry_mock, action="status")
        assert result["count"] == 1
        assert result["programs"][0]["program"] == "Flying Returns"

    def test_log_points(self, registry_mock):
        self._call(registry_mock, action="add_program", program="FR", points=1000)
        result = self._call(registry_mock, action="log_points", program="FR", points=500)
        assert result["total_points"] == 1500

    def test_log_nonexistent(self, registry_mock):
        result = self._call(registry_mock, action="log_points", program="NOPE", points=100)
        assert "error" in result

    def test_unknown_action(self, registry_mock):
        result = self._call(registry_mock, action="nope")
        assert "error" in result


# ---------------------------------------------------------------------------
# travel_packing_list
# ---------------------------------------------------------------------------


class TestPackingList:
    def _call(self, **kwargs):
        from brain.agent.toolsets.travel import _packing_list

        return _packing_list(kwargs)

    def test_basic(self):
        result = self._call(destination="Japan", duration_days=10)
        assert "essentials" in result
        assert "passport" in result["essentials"]
        assert len(result["destination_specific"]) > 0

    def test_with_activities(self):
        result = self._call(destination="Bali", activities=["beach", "hiking"])
        assert any("swimsuit" in item for item in result["activity_specific"])
        assert any("hiking" in item.lower() for item in result["activity_specific"])

    def test_with_season(self):
        result = self._call(destination="London", season="winter")
        assert any("jacket" in item.lower() for item in result["season_specific"])

    def test_missing_destination(self):
        result = self._call()
        assert "error" in result
