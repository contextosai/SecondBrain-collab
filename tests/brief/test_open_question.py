"""Open-question surface — deterministic fallback paths."""

from __future__ import annotations

from pathlib import Path

from brain.brief.open_question import _question_from_loop, surface_open_question


def test_question_from_loop_decide_form():
    q = _question_from_loop("decide on Q3 OKRs")
    assert q.startswith("What's the call on")
    assert "Q3 OKRs" in q


def test_question_from_loop_blank_returns_empty():
    assert _question_from_loop("") == ""
    assert _question_from_loop("   ") == ""


def test_surface_open_question_picks_top_priority_loop(tmp_path: Path):
    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "n.md"
    note.write_text(
        "Random text\n"
        "TODO: tiny\n"
        "OPENLOOP: decide on architecture refactor\n",
        encoding="utf-8",
    )

    out = surface_open_question(vault_dir=vault, decision_watchlist=[])
    assert out.source == "open_loop"
    assert "architecture refactor" in out.question


def test_surface_open_question_falls_back_to_watchlist(tmp_path: Path):
    vault = tmp_path / "vault"
    vault.mkdir()
    out = surface_open_question(
        vault_dir=vault,
        decision_watchlist=[
            {
                "title": "Migrate ingest pipeline",
                "assessment": "at_risk",
                "stale_commitment_count": 2,
            }
        ],
    )
    assert out.source == "watchlist"
    assert "Migrate ingest pipeline" in out.question


def test_surface_open_question_falls_back_to_generic(tmp_path: Path):
    vault = tmp_path / "vault"
    vault.mkdir()
    out = surface_open_question(vault_dir=vault, decision_watchlist=[])
    assert out.source == "fallback"
    assert "?" in out.question
