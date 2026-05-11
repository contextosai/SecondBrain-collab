"""Tests for the travel knowledge graph."""

from __future__ import annotations

from brain.config import get_settings
from brain.state import run_migrations
from brain.travel.knowledge_graph import _AIRPORTS, _HOTELS, _ROUTES, TravelKnowledgeGraph


def _init() -> TravelKnowledgeGraph:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return TravelKnowledgeGraph(settings.paths.db_path)


def test_seed_airports():
    kg = _init()
    count = kg.seed_airports()
    assert count >= 9


def test_seed_routes():
    kg = _init()
    kg.seed_airports()  # routes need airport nodes
    count = kg.seed_routes()
    assert count >= 20  # 13 routes * 2 directions = 26


def test_seed_hotels():
    kg = _init()
    count = kg.seed_hotels()
    assert count >= 15


def test_seed_all():
    kg = _init()
    counts = kg.seed_all()
    assert counts["airports"] >= 9
    assert counts["routes"] >= 20
    assert counts["hotels"] >= 15


def test_find_routes_del_goi():
    kg = _init()
    kg.seed_all()
    routes = kg.find_routes("DEL", "GOI")
    assert len(routes) >= 1
    route = routes[0]
    meta = route.get("metadata", {})
    assert "IndiGo" in meta.get("airlines", []) or len(meta.get("airlines", [])) > 0


def test_find_routes_nonexistent():
    kg = _init()
    kg.seed_all()
    routes = kg.find_routes("XXX", "YYY")
    assert len(routes) == 0


def test_get_airport():
    kg = _init()
    kg.seed_all()
    airport = kg.get_airport("DEL")
    assert airport is not None
    assert "DEL" in airport.get("node_id", "")


def test_get_hotels_by_location():
    kg = _init()
    kg.seed_all()
    hotels = kg.get_hotels_by_location("Goa")
    assert len(hotels) >= 3  # At least taj_goa, leela_goa, novotel_goa, ibis_goa, budget_goa


def test_data_counts():
    """Verify minimum seed data counts."""
    assert len(_AIRPORTS) >= 9
    assert len(_ROUTES) >= 10
    assert len(_HOTELS) >= 15
