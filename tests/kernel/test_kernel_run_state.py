"""Tests for the RunState checkpoint/resume snapshot."""

from __future__ import annotations

import json

import pytest

from brain.kernel.items import (
    GuardrailItem,
    HandoffItem,
    MessageItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)
from brain.kernel.run_context import RunBudget, RunContext
from brain.kernel.run_state import SCHEMA_VERSION as RUN_STATE_SCHEMA_VERSION
from brain.kernel.run_state import RunState, RunStateError


def _items() -> list:
    return [
        UserMessageItem(agent_name="user", content="hi"),
        MessageItem(agent_name="a", content="hello"),
        ToolCallItem(agent_name="a", tool_name="search", arguments={"q": "x"}, call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="search", output="hit", call_id="c1"),
        HandoffItem(agent_name="framework", from_agent="a", to_agent="b"),
        GuardrailItem(agent_name="framework", guardrail_name="g", stage="output", tripped=False),
    ]


def test_capture_pulls_ids_and_budget_from_context():
    ctx = RunContext(agent_name="a")
    ctx.budget.tool_calls_used = 3
    state = RunState.capture(ctx, current_agent="a", items=_items(), turn_count=2)
    assert state.current_agent == "a"
    assert state.turn_count == 2
    assert state.run_id == ctx.run_id
    assert state.trace_id == ctx.trace_id
    assert state.budget.tool_calls_used == 3
    assert state.schema_version == RUN_STATE_SCHEMA_VERSION


def test_to_dict_round_trip_preserves_items():
    ctx = RunContext(agent_name="a")
    state = RunState.capture(ctx, current_agent="a", items=_items(), turn_count=1)
    payload = state.to_dict()
    restored = RunState.from_dict(payload)
    assert len(restored.items) == len(state.items)
    assert restored.items[0].content == "hi"
    assert isinstance(restored.items[2], ToolCallItem)
    assert restored.items[2].arguments == {"q": "x"}
    assert restored.current_agent == state.current_agent
    assert restored.turn_count == state.turn_count


def test_to_json_round_trip():
    ctx = RunContext(agent_name="a")
    state = RunState.capture(ctx, current_agent="a", items=_items())
    payload = state.to_json()
    assert isinstance(payload, str)
    restored = RunState.from_json(payload)
    assert restored.current_agent == "a"
    assert len(restored.items) == len(_items())


def test_schema_version_mismatch_rejected():
    payload = {
        "schema_version": "0.9",
        "items": [],
        "budget": {},
    }
    with pytest.raises(RunStateError, match="schema version"):
        RunState.from_dict(payload)


def test_malformed_json_rejected():
    with pytest.raises(RunStateError, match="malformed"):
        RunState.from_json("not json")


def test_unknown_item_kind_rejected():
    payload = {
        "schema_version": RUN_STATE_SCHEMA_VERSION,
        "items": [{"kind": "unknown_kind", "agent_name": "a"}],
        "budget": {},
    }
    with pytest.raises(RunStateError, match="unknown run-item kind"):
        RunState.from_dict(payload)


def test_budget_unknown_fields_ignored():
    payload = {
        "schema_version": RUN_STATE_SCHEMA_VERSION,
        "items": [],
        "budget": {"max_tool_calls": 50, "future_field": "ignored"},
    }
    state = RunState.from_dict(payload)
    assert state.budget.max_tool_calls == 50


def test_resume_into_restores_budget_consumption():
    ctx = RunContext(agent_name="a")
    saved = RunState.capture(ctx, current_agent="a", items=[])
    saved.budget.tool_calls_used = 7
    saved.budget.cost_usd_cents_used = 2.5

    fresh_ctx = RunContext(agent_name="a")
    assert fresh_ctx.budget.tool_calls_used == 0
    saved.resume_into(fresh_ctx)
    assert fresh_ctx.budget.tool_calls_used == 7
    assert fresh_ctx.budget.cost_usd_cents_used == 2.5


def test_metadata_round_trips():
    ctx = RunContext(agent_name="a")
    state = RunState.capture(
        ctx,
        current_agent="a",
        items=[],
        metadata={"reason": "approval_pause", "next_step": "shell.exec"},
    )
    restored = RunState.from_json(state.to_json())
    assert restored.metadata == {"reason": "approval_pause", "next_step": "shell.exec"}


def test_pending_approvals_round_trip():
    ctx = RunContext(agent_name="a")
    pending = {
        "pending": [{"call_id": "c1", "tool_name": "shell.exec", "arguments": {"cmd": "ls"}}],
        "responses": [],
    }
    state = RunState.capture(ctx, current_agent="a", items=[], pending_approvals=pending)
    restored = RunState.from_dict(state.to_dict())
    assert restored.pending_approvals == pending


def test_default_run_id_and_budget():
    state = RunState()
    assert state.schema_version == RUN_STATE_SCHEMA_VERSION
    assert isinstance(state.budget, RunBudget)
    assert state.items == []


def test_json_is_deterministic_for_diffing():
    ctx = RunContext(agent_name="a")
    state = RunState.capture(ctx, current_agent="a", items=[])
    j = state.to_json()
    # Re-parsing and re-serialising the same state yields the same JSON.
    again = RunState.from_json(j).to_json()
    # The `saved_at` timestamp differs each time `capture()` runs but is
    # preserved through round-trip, so a single state's to_json is stable.
    assert json.loads(j) == json.loads(again)
