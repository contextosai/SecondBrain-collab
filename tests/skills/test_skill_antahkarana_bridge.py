from __future__ import annotations

import sqlite3

from brain.antahkarana.builder import build_stack
from brain.skills.antahkarana_bridge import (
    ACTION_TYPE,
    SCHEMA_VERSION,
    build_skill_gate_signal,
    record_skill_gate_with_antahkarana,
)
from brain.skills.selection_gate import evaluate_selection_gate


def test_build_skill_gate_signal_accepts_strict_improvement() -> None:
    gate = evaluate_selection_gate(baseline_score=0.6, candidate_score=0.7)

    signal = build_skill_gate_signal(skill={"name": "demo"}, gate=gate)

    assert signal["schema_version"] == SCHEMA_VERSION
    assert signal["accepted"] is True
    assert signal["outcome"] == "success"
    assert signal["regret"] is False
    assert signal["lesson"] is None


def test_build_skill_gate_signal_turns_rejection_into_regret() -> None:
    gate = evaluate_selection_gate(baseline_score=0.6, candidate_score=0.5)

    signal = build_skill_gate_signal(
        skill={"name": "demo"},
        candidate={"content_hash": "abc123"},
        gate=gate,
        rejected_buffer_path="/tmp/rejected.json",
        edit_report={"reports": [{"status": "applied"}]},
    )

    assert signal["accepted"] is False
    assert signal["outcome"] == "failure"
    assert signal["regret"] is True
    assert "held-out score regressed" in signal["lesson"]
    assert signal["evidence"]["rejected_buffer_path"] == "/tmp/rejected.json"
    assert signal["evidence"]["edit_report"]["reports"][0]["status"] == "applied"


def test_record_skill_gate_with_antahkarana_persists_karma_and_chitta(tmp_path) -> None:
    db_path = tmp_path / "antahkarana.db"
    stack = build_stack(db_path)
    gate = evaluate_selection_gate(baseline_score=0.6, candidate_score=0.55)

    result = record_skill_gate_with_antahkarana(
        stack,
        skill={"name": "demo"},
        candidate={"content_hash": "abc123"},
        gate=gate,
        rejected_buffer_path="/tmp/rejected.json",
        trace_id="skillopt-test-trace",
    )

    assert result["schema_version"] == SCHEMA_VERSION
    assert result["trace_id"] == "skillopt-test-trace"
    assert {item["layer"] for item in result["impressions"]} >= {"karma", "chitta"}
    assert len(result["trace"]) >= 2

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        karma = conn.execute(
            "SELECT * FROM karma_ledger WHERE id = ?",
            (result["karma_action_id"],),
        ).fetchone()
        memory = conn.execute(
            "SELECT * FROM chitta_memories WHERE metadata_json LIKE ?",
            ('%"source": "skill_optimizer"%',),
        ).fetchone()
        next_action = conn.execute(
            "SELECT * FROM karma_next_actions WHERE karma_id = ?",
            (result["karma_action_id"],),
        ).fetchone()

    assert karma is not None
    assert karma["action_type"] == ACTION_TYPE
    assert karma["outcome"] == "failure"
    assert karma["regret"] == 1
    assert memory is not None
    assert "Skill optimizer rejected candidate" in memory["content"]
    assert next_action is not None
    assert next_action["source"] == "regret"
