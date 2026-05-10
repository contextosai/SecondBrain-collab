from __future__ import annotations
import pytest

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_route_accepts_direct_natural_language_query(monkeypatch):
    called: dict[str, object] = {}

    def _fake_run_route(query: str, *, limit: int, json_out: bool, threshold: float) -> None:
        called.update(
            {
                "query": query,
                "limit": limit,
                "json_out": json_out,
                "threshold": threshold,
            }
        )

    monkeypatch.setattr("brain.cli.route_cmd._run_route", _fake_run_route)

    result = runner.invoke(app, ["route", "what should I do next today"])

    assert result.exit_code == 0
    assert called == {
        "query": "what should I do next today",
        "limit": 5,
        "json_out": False,
        "threshold": 0.0,
    }


def test_route_accepts_direct_query_options(monkeypatch):
    called: dict[str, object] = {}

    def _fake_run_route(query: str, *, limit: int, json_out: bool, threshold: float) -> None:
        called.update(
            {
                "query": query,
                "limit": limit,
                "json_out": json_out,
                "threshold": threshold,
            }
        )

    monkeypatch.setattr("brain.cli.route_cmd._run_route", _fake_run_route)

    result = runner.invoke(
        app,
        ["route", "--limit", "7", "--threshold", "0.3", "--json", "what should I do next today"],
    )

    assert result.exit_code == 0
    assert called == {
        "query": "what should I do next today",
        "limit": 7,
        "json_out": True,
        "threshold": 0.3,
    }


def test_route_query_subcommand_still_supported(monkeypatch):
    called: dict[str, object] = {}

    def _fake_run_route(query: str, *, limit: int, json_out: bool, threshold: float) -> None:
        called.update(
            {
                "query": query,
                "limit": limit,
                "json_out": json_out,
                "threshold": threshold,
            }
        )

    monkeypatch.setattr("brain.cli.route_cmd._run_route", _fake_run_route)

    result = runner.invoke(app, ["route", "query", "what should I do next today"])

    assert result.exit_code == 0
    assert called["query"] == "what should I do next today"
