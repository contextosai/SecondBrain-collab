"""Tests for the item applier registry + default metadata appliers."""

from __future__ import annotations

import pytest

from brain.kernel.event_envelope import EventEnvelope, make_envelope
from brain.kernel.item_applier import (
    ItemApplierRegistry,
    default_metadata_appliers,
    replay_to_state,
)
from brain.kernel.items import (
    AgentMetadataItem,
    CompactionItem,
    ErrorItem,
    ForkItem,
    MessageItem,
    SubagentStartItem,
    SubagentStopItem,
    ToolCallItem,
    TurnContextItem,
    UserMessageItem,
)


def _env(seq: int, *, source: str = "runner", run_id: str = "run-1") -> EventEnvelope:
    return make_envelope(seq=seq, run_id=run_id, source=source)


# ---------------------------------------------------------------------------
# Registry basics
# ---------------------------------------------------------------------------


def test_register_and_apply_dispatches_by_kind():
    reg = ItemApplierRegistry()
    calls: list[tuple[str, int]] = []

    def applier(state, item, envelope):
        calls.append((item.kind, envelope.seq))
        state["seen"] = state.get("seen", 0) + 1
        return state

    reg.register("message", applier)
    state = reg.apply({}, MessageItem(agent_name="a", content="hi"), _env(1))
    assert state == {"seen": 1}
    assert calls == [("message", 1)]


def test_apply_is_identity_for_unregistered_kind():
    reg = ItemApplierRegistry()
    state = {"existing": "value"}
    out = reg.apply(state, MessageItem(agent_name="a", content="x"), _env(1))
    # Identity: same dict reference, untouched.
    assert out is state
    assert out == {"existing": "value"}


def test_register_replaces_previous_applier():
    reg = ItemApplierRegistry()
    reg.register("message", lambda s, _i, _e: {**s, "v": 1})
    reg.register("message", lambda s, _i, _e: {**s, "v": 2})
    state = reg.apply({}, MessageItem(agent_name="a", content="x"), _env(1))
    assert state == {"v": 2}


def test_register_rejects_empty_kind():
    reg = ItemApplierRegistry()
    with pytest.raises(ValueError, match="kind"):
        reg.register("", lambda s, _i, _e: s)


def test_register_rejects_none_applier():
    reg = ItemApplierRegistry()
    with pytest.raises(ValueError, match="callable"):
        reg.register("message", None)  # type: ignore[arg-type]


def test_unregister_is_idempotent():
    reg = ItemApplierRegistry()
    reg.register("message", lambda s, _i, _e: s)
    reg.unregister("message")
    reg.unregister("message")
    assert not reg.has("message")


def test_kinds_returns_sorted_registered_kinds():
    reg = ItemApplierRegistry()
    reg.register("tool_call", lambda s, _i, _e: s)
    reg.register("message", lambda s, _i, _e: s)
    reg.register("error", lambda s, _i, _e: s)
    assert reg.kinds() == ["error", "message", "tool_call"]


def test_applier_exception_propagates():
    reg = ItemApplierRegistry()

    def boom(state, _item, _envelope):
        raise RuntimeError("applier blew up")

    reg.register("message", boom)
    with pytest.raises(RuntimeError, match="blew up"):
        reg.apply({}, MessageItem(agent_name="a"), _env(1))


# ---------------------------------------------------------------------------
# replay_to_state
# ---------------------------------------------------------------------------


def test_replay_to_state_empty_stream_returns_initial():
    reg = ItemApplierRegistry()
    state = replay_to_state([], reg, initial={"existing": True})
    assert state == {"existing": True}


def test_replay_to_state_initial_is_copied_not_referenced():
    reg = ItemApplierRegistry()
    seed = {"x": 1}
    state = replay_to_state([], reg, initial=seed)
    state["x"] = 99
    # Mutating the result must not mutate the caller's dict.
    assert seed == {"x": 1}


def test_replay_to_state_threads_state_across_items():
    reg = ItemApplierRegistry()

    def count_messages(state, _item, _env):
        state["msgs"] = state.get("msgs", 0) + 1
        return state

    reg.register("message", count_messages)
    stream = [(_env(i), MessageItem(agent_name="a", content=str(i))) for i in range(1, 6)]
    state = replay_to_state(stream, reg)
    assert state["msgs"] == 5


def test_replay_to_state_skips_unregistered_kinds():
    reg = ItemApplierRegistry()
    reg.register("message", lambda s, _i, _e: {**s, "msgs": s.get("msgs", 0) + 1})

    stream = [
        (_env(1), MessageItem(agent_name="a", content="x")),
        (_env(2), UserMessageItem(agent_name="user", content="y")),  # not registered
        (_env(3), MessageItem(agent_name="a", content="z")),
    ]
    state = replay_to_state(stream, reg)
    assert state == {"msgs": 2}


# ---------------------------------------------------------------------------
# default_metadata_appliers — the shipped registry
# ---------------------------------------------------------------------------


def test_default_appliers_register_expected_kinds():
    reg = default_metadata_appliers()
    expected = {
        "turn_context",
        "agent_metadata",
        "tool_call",
        "compaction",
        "error",
        "fork",
        "subagent_start",
        "subagent_stop",
    }
    assert set(reg.kinds()) == expected


def test_default_appliers_turn_context_populates_state():
    reg = default_metadata_appliers()
    ctx = TurnContextItem(
        agent_name="planner",
        model="claude-opus-4-7",
        cwd="/tmp",
        safety_mode="strict",
        budget_max_turns=10,
        budget_max_tool_calls=20,
        metadata={"locale": "en-IN"},
    )
    state = reg.apply({}, ctx, _env(1))
    assert state["model"] == "claude-opus-4-7"
    assert state["cwd"] == "/tmp"
    assert state["safety_mode"] == "strict"
    assert state["budget_max_turns"] == 10
    assert state["budget_max_tool_calls"] == 20
    assert state["turn_metadata"] == {"locale": "en-IN"}


def test_default_appliers_turn_context_merges_metadata_across_turns():
    reg = default_metadata_appliers()
    state = reg.apply(
        {},
        TurnContextItem(agent_name="a", model="m", metadata={"a": 1}),
        _env(1),
    )
    state = reg.apply(
        state,
        TurnContextItem(agent_name="a", model="m", metadata={"b": 2}),
        _env(2),
    )
    assert state["turn_metadata"] == {"a": 1, "b": 2}


def test_default_appliers_agent_metadata_replaces_tools_list():
    reg = default_metadata_appliers()
    state = reg.apply(
        {},
        AgentMetadataItem(
            agent_name="planner",
            tools=["search"],
            handoffs=["coder"],
            agent_version="v1",
        ),
        _env(1),
    )
    assert state["current_agent"] == "planner"
    assert state["tools"] == ["search"]
    assert state["agent_version"] == "v1"
    # Hand off to coder; tools list must REPLACE, not append.
    state = reg.apply(
        state,
        AgentMetadataItem(
            agent_name="coder",
            tools=["edit", "shell"],
            handoffs=["planner"],
            agent_version="v2",
        ),
        _env(2),
    )
    assert state["current_agent"] == "coder"
    assert state["tools"] == ["edit", "shell"]
    assert state["agent_version"] == "v2"


def test_default_appliers_tool_call_counts_and_tracks_invoked():
    reg = default_metadata_appliers()
    stream = [
        (_env(1), ToolCallItem(agent_name="a", tool_name="search", call_id="c1")),
        (_env(2), ToolCallItem(agent_name="a", tool_name="fetch", call_id="c2")),
        (_env(3), ToolCallItem(agent_name="a", tool_name="search", call_id="c3")),
    ]
    state = replay_to_state(stream, reg)
    assert state["tool_call_count"] == 3
    # Distinct tools only, insertion-order preserved.
    assert state["tools_invoked"] == ["search", "fetch"]


def test_default_appliers_compaction_records_range_and_count():
    reg = default_metadata_appliers()
    state = reg.apply(
        {},
        CompactionItem(agent_name="framework", original_range=(3, 17)),
        _env(20),
    )
    assert state["last_compaction_seq"] == 17
    assert state["compaction_count"] == 1
    state = reg.apply(
        state,
        CompactionItem(agent_name="framework", original_range=(20, 25)),
        _env(30),
    )
    assert state["last_compaction_seq"] == 25
    assert state["compaction_count"] == 2


def test_default_appliers_error_appends_with_envelope_metadata():
    reg = default_metadata_appliers()
    env = make_envelope(seq=42, run_id="run-1", source="runner")
    state = reg.apply(
        {},
        ErrorItem(
            agent_name="a",
            error_kind="rate_limited",
            message="429",
            retryable=True,
        ),
        env,
    )
    assert len(state["errors"]) == 1
    err = state["errors"][0]
    assert err["seq"] == 42
    assert err["ts"] == env.ts
    assert err["kind"] == "rate_limited"
    assert err["retryable"] is True


def test_default_appliers_fork_marks_lineage():
    reg = default_metadata_appliers()
    state = reg.apply(
        {},
        ForkItem(agent_name="framework", forked_from_session_id="parent", forked_at_seq=7),
        _env(1, source="fork"),
    )
    assert state["forked_from"] == "parent"
    assert state["forked_at_seq"] == 7


def test_default_appliers_subagent_lifecycle_tracks_active_set():
    reg = default_metadata_appliers()
    stream = [
        (_env(1), SubagentStartItem(agent_name="p", subagent_name="r", subagent_session_id="s1")),
        (_env(2), SubagentStartItem(agent_name="p", subagent_name="w", subagent_session_id="s2")),
        (_env(3), SubagentStopItem(agent_name="p", subagent_name="r", subagent_session_id="s1")),
    ]
    state = replay_to_state(stream, reg)
    assert state["active_subagents"] == {"s2": "w"}
    assert state["subagent_run_count"] == 1


def test_default_appliers_full_derived_state_over_synthetic_10_item_stream():
    reg = default_metadata_appliers()
    stream = [
        (
            _env(1),
            TurnContextItem(
                agent_name="planner",
                model="claude-opus",
                cwd="/repo",
                safety_mode="normal",
                budget_max_turns=5,
            ),
        ),
        (
            _env(2),
            AgentMetadataItem(
                agent_name="planner",
                tools=["search", "spawn"],
                handoffs=["coder"],
                agent_version="2026-05-28",
            ),
        ),
        (_env(3), ToolCallItem(agent_name="planner", tool_name="search", call_id="c1")),
        (_env(4), ToolCallItem(agent_name="planner", tool_name="search", call_id="c2")),
        (
            _env(5),
            SubagentStartItem(
                agent_name="planner", subagent_name="researcher", subagent_session_id="sub-1"
            ),
        ),
        (
            _env(6),
            SubagentStopItem(
                agent_name="planner",
                subagent_name="researcher",
                subagent_session_id="sub-1",
                success=True,
                final_output="ok",
            ),
        ),
        (
            _env(7),
            ErrorItem(agent_name="planner", error_kind="timeout", message="t/o", retryable=True),
        ),
        (
            _env(8),
            CompactionItem(
                agent_name="framework",
                strategy="summarize",
                original_range=(2, 6),
            ),
        ),
        (
            _env(9),
            AgentMetadataItem(
                agent_name="coder",
                tools=["edit"],
                handoffs=["planner"],
                agent_version="2026-05-28",
            ),
        ),
        (_env(10), ToolCallItem(agent_name="coder", tool_name="edit", call_id="c3")),
    ]
    state = replay_to_state(stream, reg)
    assert state["model"] == "claude-opus"
    assert state["safety_mode"] == "normal"
    assert state["budget_max_turns"] == 5
    assert state["current_agent"] == "coder"
    assert state["tools"] == ["edit"]  # most recent handoff wins
    assert state["tool_call_count"] == 3
    assert state["tools_invoked"] == ["search", "edit"]
    assert state["last_compaction_seq"] == 6
    assert state["compaction_count"] == 1
    assert state["subagent_run_count"] == 1
    assert state["active_subagents"] == {}
    assert len(state["errors"]) == 1
    assert state["errors"][0]["kind"] == "timeout"


def test_default_appliers_initial_state_seeds_a_resume():
    reg = default_metadata_appliers()
    seed = {"tool_call_count": 99, "model": "old-model"}
    stream = [
        (_env(1), ToolCallItem(agent_name="a", tool_name="search", call_id="c1")),
    ]
    state = replay_to_state(stream, reg, initial=seed)
    # The applier incremented from the seed.
    assert state["tool_call_count"] == 100
    # Untouched keys survive.
    assert state["model"] == "old-model"


# ---------------------------------------------------------------------------
# EventEnvelope guards
# ---------------------------------------------------------------------------


def test_envelope_rejects_negative_seq():
    with pytest.raises(ValueError, match="seq"):
        make_envelope(seq=-1, run_id="r", source="runner")


def test_envelope_rejects_unknown_source():
    with pytest.raises(ValueError, match="source"):
        make_envelope(seq=1, run_id="r", source="not-a-source")


def test_envelope_rejects_empty_ts():
    with pytest.raises(ValueError, match="ts"):
        # Bypass the helper so we can pass an empty ts directly.
        EventEnvelope(seq=1, ts="", run_id="r", source="runner")  # type: ignore[arg-type]


def test_envelope_is_hashable_and_value_typed():
    a = make_envelope(seq=1, run_id="r", source="runner", ts="2026-01-01T00:00:00+00:00")
    b = make_envelope(seq=1, run_id="r", source="runner", ts="2026-01-01T00:00:00+00:00")
    assert a == b
    assert hash(a) == hash(b)


def test_envelope_to_and_from_dict_round_trip():
    from brain.kernel.event_envelope import envelope_from_dict, envelope_to_dict

    env = make_envelope(
        seq=7,
        run_id="run-x",
        source="compaction",
        trace_id="trace-1",
        parent_span_id="span-1",
        ts="2026-05-28T10:00:00+00:00",
    )
    d = envelope_to_dict(env)
    assert d["source"] == "compaction"
    assert d["trace_id"] == "trace-1"
    reborn = envelope_from_dict(d)
    assert reborn == env


def test_envelope_from_dict_ignores_unknown_keys():
    from brain.kernel.event_envelope import envelope_from_dict

    payload = {
        "seq": 1,
        "ts": "2026-05-28T10:00:00+00:00",
        "run_id": "r",
        "source": "runner",
        "future_field": "ignored",
    }
    env = envelope_from_dict(payload)
    assert env.seq == 1
