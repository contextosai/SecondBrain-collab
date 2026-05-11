"""Tests for midpoint road-trip stay recommendations."""

from __future__ import annotations

from brain.travel.route_advisor import TravelRouteAdvisor


def test_recommend_midway_stays_known_corridor():
    # use_mcp=False keeps tests fast and deterministic (no network calls)
    advisor = TravelRouteAdvisor(use_mcp=False)
    result = advisor.recommend_midway_stays(
        origin="Gurgaon",
        destination="Dharamshala",
        date_start="2026-12-20",
        date_end="2026-12-21",
        max_results=4,
    )
    assert result["corridor"] is not None
    assert len(result["options"]) > 0
    assert result["options"][0]["overall_score"] > 0


def test_recommend_midway_stays_reverse_direction_supported():
    advisor = TravelRouteAdvisor(use_mcp=False)
    result = advisor.recommend_midway_stays(
        origin="Dharamshala",
        destination="Gurgaon",
        date_start="2026-12-20",
        date_end="2026-12-21",
        max_results=3,
    )
    assert result["corridor"] is not None
    assert len(result["options"]) > 0
    # In reverse direction, drive split is still positive and valid.
    assert result["options"][0]["drive_hours_from_origin"] > 0
    assert result["options"][0]["drive_hours_to_destination"] > 0


def test_recommend_midway_stays_unknown_corridor():
    advisor = TravelRouteAdvisor(use_mcp=False)
    result = advisor.recommend_midway_stays(origin="Pune", destination="Nagpur")
    assert result["corridor"] is None
    assert result["options"] == []
    assert "supported_corridors" in result


def test_recommend_midway_stays_with_budget_and_star_filter():
    advisor = TravelRouteAdvisor(use_mcp=False)
    result = advisor.recommend_midway_stays(
        origin="Gurgaon",
        destination="Dharamshala",
        date_start="2026-12-20",
        date_end="2026-12-21",
        budget_amount=6000,
        min_hotel_stars=3,
        max_results=5,
    )
    assert all(option["price_total"] <= 6000 for option in result["options"])
    assert all(option["stars"] >= 3 for option in result["options"])


def test_recommend_midway_stays_mcp_fallback_to_mock():
    """When MCP returns empty results, falls back to mock hotel search."""
    from unittest.mock import MagicMock, patch

    from brain.adapters.mcp.models import MCPCallResult

    mock_mcp_result = MCPCallResult(ok=True, output={"content": []})

    with patch("brain.travel.hotels_mcp.HotelsMCPClient.from_config") as mock_factory:
        mock_client = MagicMock()
        mock_client.is_available.return_value = True
        mock_client.search_hotels.return_value = mock_mcp_result
        mock_factory.return_value = mock_client

        with patch(
            "brain.travel.hotels_mcp.HotelsMCPClient.parse_search_response", return_value=[]
        ):
            advisor = TravelRouteAdvisor(use_mcp=True)
            result = advisor.recommend_midway_stays(
                origin="Gurgaon",
                destination="Dharamshala",
                date_start="2026-12-20",
                date_end="2026-12-21",
                max_results=3,
            )

    # Should still return results (from mock fallback)
    assert result["corridor"] is not None
    assert len(result["options"]) > 0
