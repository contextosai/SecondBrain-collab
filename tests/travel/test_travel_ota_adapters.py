"""Regression tests for OTA supplier adapters."""

from __future__ import annotations

import json

from brain.travel.ota.adapters import MCPFlightsAdapter


class _DummyClient:
    def is_available(self) -> bool:
        return True


def test_flights_adapter_filters_route_mismatch_rows() -> None:
    adapter = MCPFlightsAdapter(client=_DummyClient())  # type: ignore[arg-type]
    payload = {
        "content": [
            {
                "type": "text",
                "text": json.dumps(
                    {
                        "data": {
                            "resource_context_data": [
                                (
                                    "FLIGHT: IndiGo 6E-2316: New Delhi (DEL) → Chandigarh (IXC), "
                                    "Departs 2026-03-02 07:25 || FARE: ₹4,200"
                                ),
                                (
                                    "FLIGHT: SpiceJet SG-3402: New Delhi (DEL) → Dharamshala (DHM), "  # noqa: E501
                                    "Departs 2026-03-02 08:40 || FARE: ₹5,100"
                                ),
                            ]
                        }
                    }
                ),
            }
        ]
    }

    offers = adapter._normalize_search(
        payload,
        max_results=5,
        requested_origin="DEL",
        requested_destination="DHM",
    )

    assert len(offers) == 1
    assert "Dharamshala" in offers[0].title
