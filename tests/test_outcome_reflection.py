"""Tests for the reflection loop and scorer learning.

The whole point of this slice is *closed-loop*: human shipped/rejected
decisions retune the scorer. These tests assert the math is damped + clamped
(no runaway up/down weighting), the cache picks up file mtime changes, and the
ledger window filtering is correct.
"""

from __future__ import annotations

import importlib
import time
from datetime import datetime, timedelta, timezone

import pytest

from brain.outcomes import reflection, scorer
from brain.outcomes.ledger import OutcomeLedger
from brain.outcomes.schemas import Outcome, ScoreComponents


def _outcome(category: str, key_suffix: str, status: str = "proposed") -> Outcome:
    return Outcome(
        title=f"{category}:{key_suffix}",
        category=category,  # type: ignore[arg-type]
        why_now="x",
        suggested_action="x",
        next_step="x",
        source_key=f"{category}:{key_suffix}",
        status=status,  # type: ignore[arg-type]
    )


# --- summarize -------------------------------------------------------------


def test_summarize_aggregates_by_status_and_category() -> None:
    ledger = OutcomeLedger(":memory:")
    for i in range(4):
        ledger.upsert(_outcome("follow_up", f"a{i}"))
    ledger.upsert(_outcome("meeting_brief", "m1"))
    # human moves outcomes through lifecycle
    rows = ledger.list(limit=100)
    ledger.set_status(rows[0].outcome_id, "shipped")
    ledger.set_status(rows[1].outcome_id, "shipped")
    ledger.set_status(rows[2].outcome_id, "rejected")
    ledger.set_status(rows[4].outcome_id, "rejected")  # meeting_brief

    report = reflection.summarize(ledger, days=7)
    assert report.by_status["shipped"] == 2
    assert report.by_status["rejected"] == 2
    by_cat = {c.category: c for c in report.by_category}
    assert by_cat["follow_up"].shipped == 2
    assert by_cat["follow_up"].rejected == 1
    assert by_cat["follow_up"].ship_rate == pytest.approx(2 / 3, abs=1e-3)  # stored rounded
    assert by_cat["meeting_brief"].shipped == 0
    assert by_cat["meeting_brief"].rejected == 1


def test_summarize_respects_window() -> None:
    ledger = OutcomeLedger(":memory:")
    ledger.upsert(_outcome("follow_up", "old"))
    # Move it OUTSIDE the window by rewriting updated_at directly.
    old_iso = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    ledger.conn.execute(
        "UPDATE outcomes SET updated_at=? WHERE source_key='follow_up:old'", (old_iso,)
    )
    ledger.upsert(_outcome("follow_up", "new"))
    report = reflection.summarize(ledger, days=7)
    assert report.total == 1  # the 60-day-old row is excluded


# --- learning math ---------------------------------------------------------


def test_learn_weights_smoothing_and_bounds() -> None:
    """A clean ship sweep can't push the weight above 1.5, nor zero out a category."""
    ledger = OutcomeLedger(":memory:")
    # 10 shipped, 0 rejected → strong positive signal but should clamp to 1.5
    for i in range(10):
        o = ledger.upsert(_outcome("follow_up", f"s{i}"))
        ledger.set_status(o.outcome_id, "shipped")
    # 10 rejected → strong negative signal but should clamp to 0.5
    for i in range(10):
        o = ledger.upsert(_outcome("meeting_brief", f"r{i}"))
        ledger.set_status(o.outcome_id, "rejected")
    report = reflection.summarize(ledger, days=7)
    weights = reflection.learn_category_weights(report)
    assert 1.2 <= weights["follow_up"] <= 1.5  # damped, but firmly positive
    assert 0.5 <= weights["meeting_brief"] <= 0.8  # damped, but firmly negative


def test_learn_weights_respects_min_signal() -> None:
    """Below the min-signal floor, the prior weight stays put — no twitching on noise."""
    ledger = OutcomeLedger(":memory:")
    o = ledger.upsert(_outcome("decision_memo", "x"))
    ledger.set_status(o.outcome_id, "shipped")  # only 1 decision shipped
    report = reflection.summarize(ledger, days=7)
    weights = reflection.learn_category_weights(report, prior={"decision_memo": 0.9})
    assert weights["decision_memo"] == 0.9  # unchanged


def test_learn_weights_balanced_settles_near_one() -> None:
    """A 50/50 split should settle near the neutral 1.0, not at an extreme."""
    ledger = OutcomeLedger(":memory:")
    for i in range(5):
        o = ledger.upsert(_outcome("synthesis", f"s{i}"))
        ledger.set_status(o.outcome_id, "shipped")
    for i in range(5):
        o = ledger.upsert(_outcome("synthesis", f"r{i}"))
        ledger.set_status(o.outcome_id, "rejected")
    report = reflection.summarize(ledger, days=7)
    weights = reflection.learn_category_weights(report)
    assert 0.9 <= weights["synthesis"] <= 1.1


# --- persistence + scorer pickup ------------------------------------------


def test_save_load_weights_round_trip(tmp_path) -> None:
    weights = {"follow_up": 1.3, "decision_memo": 0.7}
    reflection.save_weights(tmp_path, weights)
    loaded = reflection.load_weights(tmp_path)
    assert loaded == weights


def test_save_clamps_extreme_values(tmp_path) -> None:
    """A corrupt/extreme weights file must never inject runaway values."""
    p = reflection.weights_path(tmp_path)
    p.write_text('{"weights": {"follow_up": 99.0, "synthesis": -3.0}}', encoding="utf-8")
    loaded = reflection.load_weights(tmp_path)
    assert loaded["follow_up"] == 1.5  # clamped to ceil
    assert loaded["synthesis"] == 0.5  # clamped to floor


def test_scorer_picks_up_saved_weights(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SB_STATE_DIR", str(tmp_path))
    # Reset scorer's cache so it re-reads under the new SB_STATE_DIR.
    importlib.reload(scorer)
    baseline = scorer.baseline_components("follow_up").strategic_value
    reflection.save_weights(tmp_path, {"follow_up": 1.4})
    # Touch mtime forward so the cache invalidates even on fast filesystems.
    time.sleep(0.01)
    reflection.save_weights(tmp_path, {"follow_up": 1.4})
    boosted = scorer.baseline_components("follow_up").strategic_value
    assert boosted == pytest.approx(baseline * 1.4, abs=0.01)


def test_scorer_unaffected_when_no_weights_file(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SB_STATE_DIR", str(tmp_path))
    importlib.reload(scorer)
    sc = scorer.baseline_components("follow_up")
    # The default baseline for follow_up is strategic_value=4.5 (see _CATEGORY_BASELINE).
    assert sc.strategic_value == 4.5


# --- rendering -------------------------------------------------------------


def test_render_empty_window_says_so_clearly() -> None:
    empty = reflection.ReflectionReport(
        since_iso="2026-05-20T00:00:00+00:00",
        until_iso="2026-05-27T00:00:00+00:00",
        days=7,
        total=0,
    )
    text = reflection.render(empty)
    assert "No outcomes" in text
    assert "sb outcome ship" in text


def test_render_includes_weight_column() -> None:
    report = reflection.ReflectionReport(
        since_iso="x",
        until_iso="y",
        days=7,
        total=2,
        by_status={"shipped": 1, "rejected": 1},
        by_category=[
            reflection.CategoryStats(category="follow_up", shipped=1, rejected=1),
        ],
    )
    text = reflection.render(report, weights={"follow_up": 1.2})
    assert "1.2" in text
    assert "follow_up" in text
