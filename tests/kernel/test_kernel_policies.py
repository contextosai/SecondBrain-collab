"""Tests for brain.kernel.policies — context policy chain."""

from __future__ import annotations

import pytest

from brain.kernel.policies import (
    ChatMessage,
    PolicyChain,
    PolicyContext,
    SlidingWindowPolicy,
    SystemPreservePolicy,
    TokenBudgetPolicy,
    ToolPairingPolicy,
    collect_tool_call_ids,
    drop_orphan_tool_messages,
    estimate_message_tokens,
    estimate_messages_tokens,
)


# ---------------------------------------------------------------------------
# Token estimation helpers
# ---------------------------------------------------------------------------


def test_estimate_message_tokens_string_content():
    msg: ChatMessage = {"role": "user", "content": "hello world"}
    assert estimate_message_tokens(msg) >= 1


def test_estimate_message_tokens_structured_content():
    msg: ChatMessage = {"role": "user", "content": [{"type": "text", "text": "abc"}]}
    assert estimate_message_tokens(msg) >= 1


def test_estimate_message_tokens_tool_calls_payload():
    msg: ChatMessage = {
        "role": "assistant_tool_calls",
        "content": None,
        "tool_calls": [{"id": "c1", "name": "x", "arguments": "{}"}],
    }
    assert estimate_message_tokens(msg) >= 1


def test_estimate_messages_tokens_sums():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "a" * 40},
        {"role": "assistant", "content": "b" * 40},
    ]
    a = estimate_messages_tokens(messages)
    b = estimate_message_tokens(messages[0]) + estimate_message_tokens(messages[1])
    assert a == b


def test_estimate_message_tokens_rejects_invalid_ratio():
    with pytest.raises(ValueError):
        estimate_message_tokens({"role": "user", "content": "x"}, chars_per_token=0)


# ---------------------------------------------------------------------------
# Tool pairing helpers
# ---------------------------------------------------------------------------


def test_collect_tool_call_ids_from_dedicated_role():
    messages: list[ChatMessage] = [
        {
            "role": "assistant_tool_calls",
            "tool_calls": [{"id": "abc"}, {"id": "def"}],
        }
    ]
    assert collect_tool_call_ids(messages) == {"abc", "def"}


def test_collect_tool_call_ids_from_assistant_role():
    messages: list[ChatMessage] = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "z1"}],
        }
    ]
    assert collect_tool_call_ids(messages) == {"z1"}


def test_drop_orphan_tool_messages_keeps_paired():
    messages: list[ChatMessage] = [
        {"role": "assistant_tool_calls", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    kept, dropped = drop_orphan_tool_messages(messages)
    assert dropped == 0
    assert len(kept) == 2


def test_drop_orphan_tool_messages_drops_orphan():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "hi"},
        {"role": "tool", "tool_call_id": "ghost", "content": "leftover"},
        {"role": "assistant", "content": "done"},
    ]
    kept, dropped = drop_orphan_tool_messages(messages)
    assert dropped == 1
    assert all(m.get("role") != "tool" for m in kept)


def test_tool_pairing_policy_idempotent_when_clean():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    decision = ToolPairingPolicy().apply(messages, PolicyContext())
    assert decision.changed is False
    assert decision.messages is messages


def test_tool_pairing_policy_drops_and_notes():
    messages: list[ChatMessage] = [
        {"role": "tool", "tool_call_id": "missing", "content": "orphan"},
        {"role": "user", "content": "hi"},
    ]
    ctx = PolicyContext()
    decision = ToolPairingPolicy().apply(messages, ctx)
    assert decision.changed is True
    assert all(m.get("role") != "tool" for m in decision.messages)
    assert ctx.notes and "tool_pairing" in ctx.notes[0]


# ---------------------------------------------------------------------------
# SlidingWindowPolicy
# ---------------------------------------------------------------------------


def test_sliding_window_keeps_recent_non_system():
    messages: list[ChatMessage] = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "u3"},
    ]
    decision = SlidingWindowPolicy(max_messages=3).apply(messages, PolicyContext())
    assert decision.changed is True
    assert decision.messages[0]["role"] == "system"
    contents = [m.get("content") for m in decision.messages if m["role"] != "system"]
    assert contents == ["u2", "a2", "u3"]


def test_sliding_window_unchanged_when_under_limit():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "a"},
    ]
    decision = SlidingWindowPolicy(max_messages=10).apply(messages, PolicyContext())
    assert decision.changed is False
    assert decision.messages is messages


def test_sliding_window_rejects_zero():
    with pytest.raises(ValueError):
        SlidingWindowPolicy(max_messages=0)


# ---------------------------------------------------------------------------
# TokenBudgetPolicy
# ---------------------------------------------------------------------------


def test_token_budget_preserves_system_and_latest():
    messages: list[ChatMessage] = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "x" * 400},
        {"role": "assistant", "content": "y" * 400},
        {"role": "user", "content": "z" * 400},
    ]
    decision = TokenBudgetPolicy(max_tokens=50).apply(messages, PolicyContext())
    assert decision.changed is True
    # System stays at head and most recent user is always preserved.
    assert decision.messages[0]["role"] == "system"
    assert decision.messages[-1]["content"] == "z" * 400


def test_token_budget_unchanged_when_under_budget():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    decision = TokenBudgetPolicy(max_tokens=10_000).apply(messages, PolicyContext())
    assert decision.changed is False


def test_token_budget_writes_metadata():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "a" * 200},
        {"role": "assistant", "content": "b" * 200},
        {"role": "user", "content": "c" * 200},
    ]
    ctx = PolicyContext()
    decision = TokenBudgetPolicy(max_tokens=30).apply(messages, ctx)
    assert decision.changed is True
    assert "token_budget" in ctx.metadata
    assert ctx.metadata["token_budget"]["dropped"] >= 1


def test_token_budget_rejects_zero_max():
    with pytest.raises(ValueError):
        TokenBudgetPolicy(max_tokens=0)


# ---------------------------------------------------------------------------
# SystemPreservePolicy
# ---------------------------------------------------------------------------


def test_system_preserve_anchors_at_head():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "hi"},
        {"role": "system", "content": "rules"},
        {"role": "assistant", "content": "ok"},
    ]
    decision = SystemPreservePolicy().apply(messages, PolicyContext())
    assert decision.changed is True
    assert decision.messages[0]["role"] == "system"


def test_system_preserve_idempotent_when_already_at_head():
    messages: list[ChatMessage] = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "hi"},
    ]
    decision = SystemPreservePolicy().apply(messages, PolicyContext())
    assert decision.changed is False


def test_system_preserve_no_system_no_change():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "ok"},
    ]
    decision = SystemPreservePolicy().apply(messages, PolicyContext())
    assert decision.changed is False


# ---------------------------------------------------------------------------
# PolicyChain
# ---------------------------------------------------------------------------


def test_chain_runs_policies_in_order():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "u1"},
        {"role": "assistant_tool_calls", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "r1"},
        {"role": "user", "content": "u2"},
    ]
    chain = PolicyChain(
        [
            SlidingWindowPolicy(max_messages=2),
            ToolPairingPolicy(),
        ]
    )
    result = chain.apply(messages)
    # Sliding window keeps last 2 (tool + user); tool_pairing removes the orphan tool.
    assert all(m.get("role") != "tool" for m in result.messages)
    assert result.applied == ["sliding_window", "tool_pairing"]
    assert result.changed is True


def test_chain_changed_count_tracks_modifying_policies():
    chain = PolicyChain([SystemPreservePolicy(), ToolPairingPolicy()])
    result = chain.apply([{"role": "user", "content": "hi"}])
    assert result.changed_count == 0
    assert result.applied == ["system_preserve", "tool_pairing"]


def test_chain_add_is_fluent_and_appends():
    chain = PolicyChain()
    chain.add(SystemPreservePolicy()).add(ToolPairingPolicy())
    assert [p.name for p in chain.policies] == ["system_preserve", "tool_pairing"]


def test_chain_shared_context_collects_notes():
    messages: list[ChatMessage] = [
        {"role": "user", "content": "u"},
        {"role": "tool", "tool_call_id": "orphan", "content": "x"},
    ]
    chain = PolicyChain([ToolPairingPolicy()])
    result = chain.apply(messages)
    assert any("tool_pairing" in n for n in result.context.notes)


def test_chain_empty_returns_input_messages():
    messages: list[ChatMessage] = [{"role": "user", "content": "hi"}]
    result = PolicyChain().apply(messages)
    assert result.messages == messages
    assert result.changed is False
    assert result.applied == []


# ---------------------------------------------------------------------------
# Realistic end-to-end pipeline
# ---------------------------------------------------------------------------


def test_full_pipeline_keeps_history_valid_and_within_budget():
    messages: list[ChatMessage] = [
        {"role": "system", "content": "you are helpful"},
        {"role": "user", "content": "old question"},
        {"role": "assistant_tool_calls", "tool_calls": [{"id": "c-old"}]},
        {"role": "tool", "tool_call_id": "c-old", "content": "old result"},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "new question " + "x" * 200},
        {"role": "assistant_tool_calls", "tool_calls": [{"id": "c-new"}]},
        {"role": "tool", "tool_call_id": "c-new", "content": "new result"},
    ]
    chain = PolicyChain(
        [
            SystemPreservePolicy(),
            SlidingWindowPolicy(max_messages=4),
            TokenBudgetPolicy(max_tokens=200),
            ToolPairingPolicy(),
        ]
    )
    result = chain.apply(messages)

    # System message is preserved at the head.
    assert result.messages[0]["role"] == "system"

    # No orphan tool results (the old tool result should be gone).
    surviving_call_ids = collect_tool_call_ids(result.messages)
    for msg in result.messages:
        if msg.get("role") == "tool":
            assert msg["tool_call_id"] in surviving_call_ids

    # Most recent user question is preserved.
    user_contents = [m["content"] for m in result.messages if m.get("role") == "user"]
    assert any("new question" in c for c in user_contents)
