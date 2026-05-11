"""Travel knowledge graph built on top of ContextGraphStore."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.graph.models import GraphEdge, GraphNode
from brain.graph.store import ContextGraphStore

# ── Seed data ──────────────────────────────────────────────────────────

_AIRPORTS = [
    {
        "code": "DEL",
        "name": "Indira Gandhi International Airport",
        "city": "New Delhi",
        "region": "delhi",
    },
    {
        "code": "BOM",
        "name": "Chhatrapati Shivaji Maharaj International Airport",
        "city": "Mumbai",
        "region": "maharashtra",
    },
    {
        "code": "BLR",
        "name": "Kempegowda International Airport",
        "city": "Bengaluru",
        "region": "karnataka",
    },
    {
        "code": "MAA",
        "name": "Chennai International Airport",
        "city": "Chennai",
        "region": "tamil_nadu",
    },
    {
        "code": "CCU",
        "name": "Netaji Subhas Chandra Bose International Airport",
        "city": "Kolkata",
        "region": "west_bengal",
    },
    {
        "code": "HYD",
        "name": "Rajiv Gandhi International Airport",
        "city": "Hyderabad",
        "region": "telangana",
    },
    {"code": "GOI", "name": "Goa International Airport", "city": "Goa", "region": "goa"},
    {"code": "COK", "name": "Cochin International Airport", "city": "Kochi", "region": "kerala"},
    {
        "code": "JAI",
        "name": "Jaipur International Airport",
        "city": "Jaipur",
        "region": "rajasthan",
    },
    {
        "code": "AMD",
        "name": "Sardar Vallabhbhai Patel International Airport",
        "city": "Ahmedabad",
        "region": "gujarat",
    },
]

_ROUTES = [
    {
        "from": "DEL",
        "to": "GOI",
        "airlines": ["IndiGo", "Air India", "SpiceJet"],
        "duration_min": 155,
        "base_price": 4500,
    },
    {
        "from": "DEL",
        "to": "BOM",
        "airlines": ["IndiGo", "Air India", "Vistara", "SpiceJet"],
        "duration_min": 130,
        "base_price": 4000,
    },
    {
        "from": "DEL",
        "to": "BLR",
        "airlines": ["IndiGo", "Air India", "Vistara"],
        "duration_min": 165,
        "base_price": 5000,
    },
    {
        "from": "DEL",
        "to": "MAA",
        "airlines": ["IndiGo", "Air India"],
        "duration_min": 170,
        "base_price": 5200,
    },
    {
        "from": "DEL",
        "to": "COK",
        "airlines": ["IndiGo", "Air India"],
        "duration_min": 195,
        "base_price": 6000,
    },
    {
        "from": "DEL",
        "to": "JAI",
        "airlines": ["IndiGo", "SpiceJet"],
        "duration_min": 65,
        "base_price": 2500,
    },
    {
        "from": "BOM",
        "to": "GOI",
        "airlines": ["IndiGo", "SpiceJet", "Akasa Air"],
        "duration_min": 75,
        "base_price": 3000,
    },
    {
        "from": "BOM",
        "to": "BLR",
        "airlines": ["IndiGo", "Air India", "Vistara"],
        "duration_min": 100,
        "base_price": 3500,
    },
    {
        "from": "BLR",
        "to": "GOI",
        "airlines": ["IndiGo", "SpiceJet"],
        "duration_min": 80,
        "base_price": 3200,
    },
    {
        "from": "BLR",
        "to": "COK",
        "airlines": ["IndiGo", "Air India"],
        "duration_min": 70,
        "base_price": 2800,
    },
    {
        "from": "CCU",
        "to": "DEL",
        "airlines": ["IndiGo", "Air India", "Vistara"],
        "duration_min": 140,
        "base_price": 4200,
    },
    {
        "from": "HYD",
        "to": "DEL",
        "airlines": ["IndiGo", "Air India"],
        "duration_min": 130,
        "base_price": 4000,
    },
    {"from": "HYD", "to": "GOI", "airlines": ["IndiGo"], "duration_min": 90, "base_price": 3500},
]

_HOTELS = [
    {
        "id": "taj_goa",
        "name": "Taj Exotica Resort",
        "location": "Goa",
        "stars": 5,
        "base_price": 15000,
        "amenities": ["pool", "spa", "beach", "restaurant", "gym"],
    },
    {
        "id": "leela_goa",
        "name": "The Leela Goa",
        "location": "Goa",
        "stars": 5,
        "base_price": 12000,
        "amenities": ["pool", "spa", "beach", "restaurant"],
    },
    {
        "id": "novotel_goa",
        "name": "Novotel Goa Dona Sylvia",
        "location": "Goa",
        "stars": 4,
        "base_price": 7000,
        "amenities": ["pool", "restaurant", "beach"],
    },
    {
        "id": "ibis_goa",
        "name": "ibis Goa",
        "location": "Goa",
        "stars": 3,
        "base_price": 3500,
        "amenities": ["restaurant", "wifi"],
    },
    {
        "id": "taj_mumbai",
        "name": "Taj Mahal Palace",
        "location": "Mumbai",
        "stars": 5,
        "base_price": 20000,
        "amenities": ["pool", "spa", "restaurant", "gym", "bar"],
    },
    {
        "id": "trident_mumbai",
        "name": "Trident Nariman Point",
        "location": "Mumbai",
        "stars": 5,
        "base_price": 14000,
        "amenities": ["pool", "spa", "restaurant", "gym"],
    },
    {
        "id": "oberoi_blr",
        "name": "The Oberoi",
        "location": "Bengaluru",
        "stars": 5,
        "base_price": 13000,
        "amenities": ["pool", "spa", "restaurant", "gym"],
    },
    {
        "id": "itc_blr",
        "name": "ITC Gardenia",
        "location": "Bengaluru",
        "stars": 5,
        "base_price": 11000,
        "amenities": ["pool", "spa", "restaurant"],
    },
    {
        "id": "vivanta_cok",
        "name": "Vivanta Kochi",
        "location": "Kochi",
        "stars": 4,
        "base_price": 6500,
        "amenities": ["pool", "restaurant", "spa"],
    },
    {
        "id": "marriott_cok",
        "name": "Kochi Marriott",
        "location": "Kochi",
        "stars": 5,
        "base_price": 9000,
        "amenities": ["pool", "spa", "restaurant", "gym"],
    },
    {
        "id": "jai_mahal_jai",
        "name": "Jai Mahal Palace",
        "location": "Jaipur",
        "stars": 5,
        "base_price": 12000,
        "amenities": ["pool", "spa", "restaurant", "heritage"],
    },
    {
        "id": "rambagh_jai",
        "name": "Rambagh Palace",
        "location": "Jaipur",
        "stars": 5,
        "base_price": 25000,
        "amenities": ["pool", "spa", "restaurant", "heritage", "gym"],
    },
    {
        "id": "holiday_inn_jai",
        "name": "Holiday Inn Jaipur",
        "location": "Jaipur",
        "stars": 3,
        "base_price": 4000,
        "amenities": ["restaurant", "pool", "wifi"],
    },
    {
        "id": "budget_goa",
        "name": "OYO Calangute Stay",
        "location": "Goa",
        "stars": 2,
        "base_price": 1500,
        "amenities": ["wifi", "ac"],
    },
    {
        "id": "taj_del",
        "name": "Taj Palace New Delhi",
        "location": "New Delhi",
        "stars": 5,
        "base_price": 18000,
        "amenities": ["pool", "spa", "restaurant", "gym", "bar"],
    },
    {
        "id": "ibis_del",
        "name": "ibis New Delhi",
        "location": "New Delhi",
        "stars": 3,
        "base_price": 3000,
        "amenities": ["restaurant", "wifi"],
    },
]


class TravelKnowledgeGraph:
    """Travel knowledge graph wrapping ContextGraphStore."""

    def __init__(self, db_path: Path):
        self.graph = ContextGraphStore(db_path)

    def seed_airports(self) -> int:
        count = 0
        for apt in _AIRPORTS:
            node = GraphNode(
                node_id=f"airport:{apt['code']}",
                node_type="travel_airport",
                name=apt["name"],
                metadata={
                    "code": apt["code"],
                    "city": apt["city"],
                    "region": apt["region"],
                },
            )
            self.graph.upsert_node(node)
            count += 1
            # Also create region node
            region_id = f"region:{apt['region']}"
            self.graph.upsert_node(
                GraphNode(
                    node_id=region_id,
                    node_type="travel_region",
                    name=apt["region"].replace("_", " ").title(),
                    metadata={"region_key": apt["region"]},
                )
            )
            self.graph.upsert_edge(
                GraphEdge(
                    edge_id=f"airport_in_region:{apt['code']}:{apt['region']}",
                    from_node_id=f"airport:{apt['code']}",
                    to_node_id=region_id,
                    edge_type="located_in",
                    metadata={},
                )
            )
        return count

    def seed_routes(self) -> int:
        count = 0
        for route in _ROUTES:
            edge = GraphEdge(
                edge_id=f"route:{route['from']}:{route['to']}",
                from_node_id=f"airport:{route['from']}",
                to_node_id=f"airport:{route['to']}",
                edge_type="flight_route",
                metadata={
                    "airlines": route["airlines"],
                    "duration_min": route["duration_min"],
                    "base_price": route["base_price"],
                },
            )
            self.graph.upsert_edge(edge)
            count += 1
            # Add reverse route
            rev_edge = GraphEdge(
                edge_id=f"route:{route['to']}:{route['from']}",
                from_node_id=f"airport:{route['to']}",
                to_node_id=f"airport:{route['from']}",
                edge_type="flight_route",
                metadata={
                    "airlines": route["airlines"],
                    "duration_min": route["duration_min"],
                    "base_price": route["base_price"],
                },
            )
            self.graph.upsert_edge(rev_edge)
            count += 1
        return count

    def seed_hotels(self) -> int:
        count = 0
        for hotel in _HOTELS:
            node = GraphNode(
                node_id=f"hotel:{hotel['id']}",
                node_type="travel_hotel",
                name=hotel["name"],
                metadata={
                    "location": hotel["location"],
                    "stars": hotel["stars"],
                    "base_price": hotel["base_price"],
                    "amenities": hotel["amenities"],
                },
            )
            self.graph.upsert_node(node)
            count += 1
        return count

    def seed_all(self) -> dict[str, int]:
        airports = self.seed_airports()
        routes = self.seed_routes()
        hotels = self.seed_hotels()
        return {"airports": airports, "routes": routes, "hotels": hotels}

    def find_routes(self, origin: str, dest: str) -> list[dict[str, Any]]:
        """Find direct flight routes between two airport codes."""
        import json as _json
        import sqlite3

        from brain.state.db import get_connection

        origin_id = f"airport:{origin}"
        dest_id = f"airport:{dest}"
        with get_connection(self.graph.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT edge_id, from_node_id, to_node_id, edge_type, metadata_json
                FROM graph_edges
                WHERE from_node_id = ? AND to_node_id = ? AND edge_type = 'flight_route'
                """,
                (origin_id, dest_id),
            ).fetchall()
        results = []
        for row in rows:
            d = dict(row)
            raw_meta = d.get("metadata_json", "{}")
            if isinstance(raw_meta, str):
                try:
                    d["metadata"] = _json.loads(raw_meta)
                except _json.JSONDecodeError:
                    d["metadata"] = {}
            results.append(d)
        return results

    def get_airport(self, code: str) -> dict[str, Any] | None:
        return self.graph.get_node_with_neighbors(f"airport:{code}")

    def get_hotels_by_location(self, location: str) -> list[dict[str, Any]]:
        import json as _json

        results = self.graph.query_nodes("type:travel_hotel", limit=100)
        matching = []
        for node in results:
            meta = node.get("metadata_json", "{}")
            if isinstance(meta, str):
                try:
                    meta = _json.loads(meta)
                except _json.JSONDecodeError:
                    meta = {}
            if isinstance(meta, dict) and meta.get("location", "").lower() == location.lower():
                matching.append(node)
        return matching
