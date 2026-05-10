"""Tests for the travel CLI commands."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def test_travel_help():
    result = runner.invoke(app, ["travel", "--help"])
    assert result.exit_code == 0
    assert "travel" in result.output.lower() or "plan" in result.output.lower()


def test_travel_maps_ground_requires_shared_gemini_setup_hint(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    result = runner.invoke(app, ["travel", "maps-ground", "things to do in goa"])
    assert result.exit_code == 1
    assert "Gemini API key is not set" in result.output
    assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in result.output


def test_travel_intents():
    result = runner.invoke(app, ["travel", "intents", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert isinstance(data, list)
    assert any(item["intent_id"] == "trip_plan" for item in data)


def test_travel_decisions():
    runner.invoke(
        app,
        [
            "travel",
            "ask",
            "best hotels midway between Gurgaon and Dharamshala",
            "--dates",
            "2026-12-20,2026-12-21",
            "--max-results",
            "3",
            "--json",
        ],
    )
    result = runner.invoke(app, ["travel", "decisions", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert isinstance(data, list)
    assert len(data) >= 1


def test_travel_semantic():
    result = runner.invoke(
        app,
        [
            "travel",
            "semantic",
            "best hotels midway between Gurgaon and Dharamshala",
            "--dates",
            "2026-12-20,2026-12-21",
            "--max-results",
            "3",
            "--json",
        ],
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["intent"] == "midway_stay"
    assert "semantic_layers" in data
    assert "content" in data["semantic_layers"]


def test_travel_kg_seed():
    result = runner.invoke(app, ["travel", "kg-seed", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["airports"] >= 9
    assert data["routes"] >= 20
    assert data["hotels"] >= 15


def test_travel_plan():
    result = runner.invoke(
        app,
        [
            "travel",
            "plan",
            "Goa",
            "--origin",
            "DEL",
            "--dates",
            "2026-12-20,2026-12-25",
            "--budget",
            "80000",
            "--json",
        ],
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert "goal" in data
    assert "plans" in data
    assert data["goal"]["destination"] == "Goa"
    assert len(data["plans"]) > 0


def test_travel_goals():
    # Create a goal first
    runner.invoke(
        app,
        [
            "travel",
            "plan",
            "Mumbai",
            "--origin",
            "DEL",
            "--dates",
            "2026-12-20,2026-12-22",
            "--budget",
            "30000",
            "--json",
        ],
    )
    result = runner.invoke(app, ["travel", "goals", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert len(data) >= 1


def test_travel_goal_detail():
    # Create a goal first
    create_result = runner.invoke(
        app,
        [
            "travel",
            "plan",
            "Jaipur",
            "--origin",
            "DEL",
            "--dates",
            "2026-12-20,2026-12-22",
            "--budget",
            "25000",
            "--json",
        ],
    )
    assert create_result.exit_code == 0
    create_data = json.loads(create_result.output)
    goal_id = create_data["goal"]["goal_id"]

    result = runner.invoke(app, ["travel", "goal", goal_id, "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["goal"]["goal_id"] == goal_id
    assert len(data["events"]) >= 1


def test_travel_simulate():
    create_result = runner.invoke(
        app,
        [
            "travel",
            "plan",
            "Kochi",
            "--origin",
            "DEL",
            "--dates",
            "2026-12-20,2026-12-25",
            "--budget",
            "60000",
            "--json",
        ],
    )
    assert create_result.exit_code == 0
    create_data = json.loads(create_result.output)
    goal_id = create_data["goal"]["goal_id"]

    result = runner.invoke(app, ["travel", "simulate", goal_id, "--runs", "30", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert len(data) > 0
    assert "delay_probability" in data[0]


def test_travel_recommend():
    create_result = runner.invoke(
        app,
        [
            "travel",
            "plan",
            "Bengaluru",
            "--origin",
            "DEL",
            "--dates",
            "2026-12-20,2026-12-25",
            "--budget",
            "70000",
            "--json",
        ],
    )
    assert create_result.exit_code == 0
    create_data = json.loads(create_result.output)
    goal_id = create_data["goal"]["goal_id"]

    # Simulate first
    runner.invoke(app, ["travel", "simulate", goal_id, "--runs", "30", "--json"])

    result = runner.invoke(app, ["travel", "recommend", goal_id, "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["status"] == "recommended"


def test_travel_book_requires_confirm():
    result = runner.invoke(app, ["travel", "book", "fake_goal", "fake_plan"])
    assert result.exit_code != 0


def test_travel_monitor():
    result = runner.invoke(app, ["travel", "monitor", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert isinstance(data, list)


def test_travel_preferences():
    result = runner.invoke(app, ["travel", "preferences", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert isinstance(data, list)


def test_travel_kg_query():
    # Seed first
    runner.invoke(app, ["travel", "kg-seed"])

    result = runner.invoke(app, ["travel", "kg-query", "--query", "route:DEL:GOI", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert len(data) >= 1


def test_travel_midway():
    result = runner.invoke(
        app,
        [
            "travel",
            "midway",
            "Gurgaon",
            "Dharamshala",
            "--dates",
            "2026-12-20,2026-12-21",
            "--max-results",
            "3",
            "--json",
        ],
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["corridor"] is not None
    assert len(data["options"]) > 0


def test_travel_ask_midway():
    result = runner.invoke(
        app,
        [
            "travel",
            "ask",
            "best hotels midway between Gurgaon and Dharamshala",
            "--dates",
            "2026-12-20,2026-12-21",
            "--max-results",
            "3",
            "--json",
        ],
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["intent"] == "midway_stay"
    assert len(data["recommendations"]) > 0
