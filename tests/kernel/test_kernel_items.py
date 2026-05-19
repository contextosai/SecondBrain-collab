"""Tests for the typed RunItem taxonomy and transcript helpers."""

from __future__ import annotations

from brain.kernel.items import (
    GuardrailItem,
    HandoffItem,
    MessageItem,
    ReasoningItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
    filter_items,
    pair_tool_calls,
    to_messages,
)


def test_item_kinds_are_distinct_and_typed():
    items = [
        UserMessageItem(agent_name="user", content="hi"),
        MessageItem(agent_name="a", content="hello"),
        ToolCallItem(agent_name="a", tool_name="search", arguments={"q": "x"}, call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="search", output="hit", call_id="c1"),
        HandoffItem(agent_name="framework", from_agent="a", to_agent="b"),
        ReasoningItem(agent_name="a", content="thinking..."),
        GuardrailItem(agent_name="framework", guardrail_name="g", stage="input", tripped=False),
    ]
    kinds = {it.kind for it in items}
    assert kinds == {
        "user_message",
        "message",
        "tool_call",
        "tool_output",
        "handoff",
        "reasoning",
        "guardrail",
    }


def test_filter_items_by_kind():
    items = [
        UserMessageItem(agent_name="user", content="hi"),
        MessageItem(agent_name="a", content="hello"),
        MessageItem(agent_name="b", content="howdy"),
    ]
    msgs = filter_items(items, kind="message")
    assert len(msgs) == 2
    assert all(it.kind == "message" for it in msgs)


def test_filter_items_by_agent():
    items = [
        MessageItem(agent_name="a", content="x"),
        MessageItem(agent_name="b", content="y"),
    ]
    only_a = filter_items(items, agent_name="a")
    assert len(only_a) == 1
    assert only_a[0].content == "x"


def test_pair_tool_calls_matches_by_call_id():
    items = [
        ToolCallItem(agent_name="a", tool_name="search", call_id="c1"),
        ToolCallItem(agent_name="a", tool_name="search", call_id="c2"),
        ToolOutputItem(agent_name="a", tool_name="search", output="x", call_id="c2"),
        ToolOutputItem(agent_name="a", tool_name="search", output="y", call_id="c1"),
    ]
    pairs = pair_tool_calls(items)
    assert len(pairs) == 2
    matched = {call.call_id: out.output for call, out in pairs if out is not None}
    assert matched == {"c1": "y", "c2": "x"}


def test_pair_tool_calls_falls_back_to_tool_name():
    items = [
        ToolCallItem(agent_name="a", tool_name="search"),
        ToolOutputItem(agent_name="a", tool_name="search", output="hit"),
    ]
    pairs = pair_tool_calls(items)
    assert len(pairs) == 1
    assert pairs[0][1].output == "hit"


def test_pair_tool_calls_returns_none_for_unmatched():
    items = [ToolCallItem(agent_name="a", tool_name="search", call_id="c1")]
    pairs = pair_tool_calls(items)
    assert len(pairs) == 1
    assert pairs[0][1] is None


def test_to_messages_flattens_transcript():
    items = [
        UserMessageItem(agent_name="user", content="hi"),
        MessageItem(agent_name="a", content="hello"),
        ToolCallItem(agent_name="a", tool_name="search", arguments={"q": "x"}, call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="search", output="hit", call_id="c1"),
        HandoffItem(agent_name="framework", from_agent="a", to_agent="b"),
        GuardrailItem(agent_name="framework", guardrail_name="g", stage="input", tripped=False),
        MessageItem(agent_name="b", content="took over"),
    ]
    messages = to_messages(items)
    roles = [m["role"] for m in messages]
    # handoff and guardrail items skipped
    assert roles == ["user", "assistant", "tool_call", "tool_result", "assistant"]
    assert messages[2]["arguments"] == {"q": "x"}
    assert messages[3]["output"] == "hit"


def test_to_messages_preserves_assistant_role():
    items = [MessageItem(agent_name="a", content="x", role="system")]
    msgs = to_messages(items)
    assert msgs[0]["role"] == "system"
