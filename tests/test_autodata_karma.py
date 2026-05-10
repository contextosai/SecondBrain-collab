"""Tests for the AutoData → Karma feed.

Covers:
  • Accepted round writes a non-regret KarmaEntry with action_type='autodata_round'
  • Rejected round writes a regret KarmaEntry with a lesson string
  • make_karma_feed wires correctly into AutoDataLoop
  • karma_bridge maps 'autodata_round' → 'autodata' lane
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.db import ensure_schema
from brain.antahkarana.karma.ledger import KarmaLedger
from brain.autodata import make_karma_feed, record_round
from brain.autotune.karma_bridge import KARMA_ACTION_TO_LANE, lane_for_action_type


@pytest.fixture
def ledger(tmp_path: Path) -> KarmaLedger:
    db = tmp_path / "karma.db"
    ensure_schema(db)
    return KarmaLedger(db, AntahkaranaConfig())


# ──────────────────────────────────────────────────────────────────────────────
# record_round


def test_accepted_round_records_non_regret(ledger: KarmaLedger):
    payload = {
        "source_id": "paper-01",
        "round": 2,
        "weak_avg": 0.40,
        "strong_avg": 0.80,
        "gap": 0.40,
        "accepted": True,
        "reasons": [],
    }
    action_id = record_round(ledger, payload, trace_id="traj_test")
    assert action_id is not None and action_id.startswith("autodata_")

    entries = ledger.get_recent(limit=10)
    assert len(entries) == 1
    e = entries[0]
    assert e.action_type == "autodata_round"
    assert e.outcome == "success"
    assert e.regret is False
    assert e.lesson is None
    assert "paper-01" in e.input_summary
    assert "weak=0.40" in e.output_summary
    assert "strong=0.80" in e.output_summary


def test_rejected_round_records_regret_with_lesson(ledger: KarmaLedger):
    payload = {
        "source_id": "paper-02",
        "round": 4,
        "weak_avg": 0.55,
        "strong_avg": 0.65,
        "gap": 0.10,
        "accepted": False,
        "reasons": ["gap=0.10 < 0.20", "weak_avg=0.55 > 0.65"],
    }
    record_round(ledger, payload)
    entries = ledger.get_recent(limit=10)
    assert len(entries) == 1
    e = entries[0]
    assert e.outcome == "failure"
    assert e.regret is True
    assert "gap=0.10 < 0.20" in (e.lesson or "")


def test_record_round_swallows_malformed_payload(ledger: KarmaLedger):
    """A bad payload must not raise — karma feed is best-effort."""
    # Missing 'reasons' should still write something OR return None safely.
    out = record_round(ledger, {"source_id": "x", "round": "not-an-int"})
    # Either the write happened or we returned None — never a raise.
    assert out is None or isinstance(out, str)


# ──────────────────────────────────────────────────────────────────────────────
# make_karma_feed integration


def test_make_karma_feed_filters_by_action_type(ledger: KarmaLedger):
    feed = make_karma_feed(ledger)
    feed("autodata.round", {"source_id": "wrong-type", "accepted": True})  # not the right action
    assert ledger.get_recent(limit=10) == []

    feed(
        "autodata_round",
        {
            "source_id": "right-type",
            "round": 1,
            "weak_avg": 0.4,
            "strong_avg": 0.8,
            "gap": 0.4,
            "accepted": True,
            "reasons": [],
        },
    )
    entries = ledger.get_recent(limit=10)
    assert len(entries) == 1
    assert "right-type" in entries[0].input_summary


# ──────────────────────────────────────────────────────────────────────────────
# Loop integration — feed flows through the orchestrator


def test_autodataloop_feeds_karma_per_round(ledger: KarmaLedger):
    from brain.autodata import AutoDataConfig, AutoDataLoop
    from brain.autodata.fixtures import StubProvider, load_fixture, make_fixture_router

    fixture_path = (
        Path(__file__).resolve().parent.parent
        / "brain"
        / "autotune"
        / "fixtures"
        / "autodata.smoke.yaml"
    )
    fixture = load_fixture(fixture_path)
    provider = StubProvider(make_fixture_router(fixture))

    cfg = AutoDataConfig(max_rounds=2, weak_invocations=1, strong_invocations=1)
    loop = AutoDataLoop.from_providers(
        challenger=provider,
        qv=provider,
        weak=provider,
        strong=provider,
        judge=provider,
        config=cfg,
        karma_feed=make_karma_feed(ledger),
    )
    src = fixture.sources[0]
    res = loop.generate_for_source(source_text=src.text, source_id=src.id, title=src.title)

    entries = ledger.get_recent(limit=10)
    # At least one karma row was written for the source.
    assert len(entries) >= 1
    assert all(e.action_type == "autodata_round" for e in entries)
    if res.accepted:
        assert any(e.regret is False for e in entries)


# ──────────────────────────────────────────────────────────────────────────────
# karma_bridge mapping


def test_autodata_round_action_maps_to_autodata_lane():
    assert KARMA_ACTION_TO_LANE.get("autodata_round") == "autodata"
    assert lane_for_action_type("autodata_round") == "autodata"


def test_unknown_action_does_not_map():
    assert lane_for_action_type("not-a-real-action") is None
