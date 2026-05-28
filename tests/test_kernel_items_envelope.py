"""Tests for the extended RunItem taxonomy and approval pairing helper.

Covers the bookkeeping items added alongside the typed session-log
upgrade:

* every new item type round-trips through ``dataclasses.asdict``;
* every new kind shows up in :data:`BOOKKEEPING_KINDS`;
* the kinds are pairwise distinct (no Literal collisions);
* :func:`to_messages` skips every bookkeeping item — assistant /
  user / tool / reasoning items continue to round-trip;
* :func:`pair_approvals` matches by ``call_id`` only, with no
  fall-through to tool_name and no false matches across requests.
"""

from __future__ import annotations

from dataclasses import asdict

import pytest

from brain.kernel.items import (
    BOOKKEEPING_KINDS,
    AgentMetadataItem,
    ApprovalDecisionItem,
    ApprovalRequestItem,
    CompactionItem,
    ErrorItem,
    ForkItem,
    GuardrailItem,
    HandoffItem,
    MessageItem,
    ReasoningItem,
    RunItem,
    SubagentStartItem,
    SubagentStopItem,
    ToolCallItem,
    ToolOutputItem,
    TurnContextItem,
    UserMessageItem,
    filter_items,
    pair_approvals,
    pair_tool_calls,
    to_messages,
)


# ---------------------------------------------------------------------------
# Round-trip via dataclasses.asdict
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "item",
    [
        TurnContextItem(
            agent_name="planner",
            model="claude-opus-4-7",
            cwd="/opt/SecondBrain",
            safety_mode="normal",
            budget_max_turns=20,
            budget_max_tool_calls=50,
            metadata={"locale": "en-IN"},
        ),
        AgentMetadataItem(
            agent_name="planner",
            agent_instructions="Plan first, then act.",
            tools=["search", "fetch"],
            handoffs=["coder", "critic"],
            output_schema_name="PlanOutput",
            agent_version="2026-05-28",
        ),
        ApprovalRequestItem(
            agent_name="coder",
            tool_name="shell",
            call_id="call-abc",
            arguments={"cmd": "ls"},
            justification="needs filesystem listing",
        ),
        ApprovalDecisionItem(
            agent_name="coder",
            tool_name="shell",
            call_id="call-abc",
            approved=True,
            approver="user",
            reason="ack",
        ),
        CompactionItem(
            agent_name="framework",
            strategy="summarize",
            original_range=(3, 17),
            summary_message="earlier turns summarised",
            tokens_before=12000,
            tokens_after=900,
        ),
        ForkItem(
            agent_name="framework",
            forked_from_session_id="sess-parent",
            forked_at_seq=42,
        ),
        ErrorItem(
            agent_name="coder",
            error_kind="rate_limited",
            message="429 too many requests",
            retryable=True,
            suggestion="back off",
            context={"retry_after": 30},
        ),
        SubagentStartItem(
            agent_name="planner",
            subagent_name="researcher",
            subagent_session_id="sess-sub-1",
            parent_call_id="call-spawn",
        ),
        SubagentStopItem(
            agent_name="planner",
            subagent_name="researcher",
            subagent_session_id="sess-sub-1",
            success=True,
            final_output="found 3 sources",
        ),
    ],
)
def test_new_items_round_trip_through_asdict(item):
    d = asdict(item)
    # The discriminator survives the round-trip and matches the dataclass.
    assert d["kind"] == item.kind
    # Every base field is present.
    assert "agent_name" in d
    assert "created_at" in d
    # Reconstruct from the dict; field-for-field equality.
    reborn = type(item)(**d)
    assert reborn == item


def test_new_items_inherit_created_at_and_agent_name():
    item = TurnContextItem(agent_name="planner")
    assert isinstance(item.created_at, str)
    assert item.agent_name == "planner"


# ---------------------------------------------------------------------------
# RunItem union acceptance
# ---------------------------------------------------------------------------


def test_run_item_union_accepts_every_new_kind():
    items: list[RunItem] = [
        TurnContextItem(agent_name="a"),
        AgentMetadataItem(agent_name="a"),
        ApprovalRequestItem(agent_name="a", call_id="c1"),
        ApprovalDecisionItem(agent_name="a", call_id="c1"),
        CompactionItem(agent_name="a"),
        ForkItem(agent_name="a"),
        ErrorItem(agent_name="a"),
        SubagentStartItem(agent_name="a", subagent_session_id="s"),
        SubagentStopItem(agent_name="a", subagent_session_id="s"),
    ]
    # All kinds are distinct.
    assert len({it.kind for it in items}) == len(items)


def test_bookkeeping_kinds_covers_every_new_item():
    new_kinds = {
        TurnContextItem(agent_name="a").kind,
        AgentMetadataItem(agent_name="a").kind,
        ApprovalRequestItem(agent_name="a").kind,
        ApprovalDecisionItem(agent_name="a").kind,
        CompactionItem(agent_name="a").kind,
        ForkItem(agent_name="a").kind,
        ErrorItem(agent_name="a").kind,
        SubagentStartItem(agent_name="a", subagent_session_id="s").kind,
        SubagentStopItem(agent_name="a", subagent_session_id="s").kind,
    }
    assert new_kinds <= BOOKKEEPING_KINDS


def test_bookkeeping_kinds_includes_legacy_handoff_and_guardrail():
    # Pre-existing handoff / guardrail items are bookkeeping too — make
    # sure we didn't accidentally drop them when adding the new ones.
    assert "handoff" in BOOKKEEPING_KINDS
    assert "guardrail" in BOOKKEEPING_KINDS


def test_bookkeeping_kinds_excludes_llm_visible():
    for visible in ("user_message", "message", "tool_call", "tool_output", "reasoning"):
        assert visible not in BOOKKEEPING_KINDS


# ---------------------------------------------------------------------------
# to_messages — bookkeeping items must be skipped
# ---------------------------------------------------------------------------


def test_to_messages_skips_all_new_bookkeeping_items():
    items = [
        UserMessageItem(agent_name="user", content="hi"),
        TurnContextItem(agent_name="a", model="m"),
        AgentMetadataItem(agent_name="a"),
        MessageItem(agent_name="a", content="hello"),
        ApprovalRequestItem(agent_name="a", call_id="c1", tool_name="shell"),
        ApprovalDecisionItem(agent_name="a", call_id="c1", tool_name="shell", approved=True),
        ToolCallItem(agent_name="a", tool_name="shell", call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="shell", output="ok", call_id="c1"),
        CompactionItem(agent_name="framework"),
        ForkItem(agent_name="framework"),
        ErrorItem(agent_name="a", error_kind="timeout"),
        SubagentStartItem(agent_name="a", subagent_session_id="s"),
        SubagentStopItem(agent_name="a", subagent_session_id="s"),
        HandoffItem(agent_name="framework", from_agent="a", to_agent="b"),
        GuardrailItem(agent_name="framework", guardrail_name="g"),
        ReasoningItem(agent_name="a", content="..."),
        MessageItem(agent_name="b", content="took over"),
    ]
    msgs = to_messages(items)
    roles = [m["role"] for m in msgs]
    # Only LLM-visible items remain — user, assistant, tool_call,
    # tool_result, reasoning, assistant.
    assert roles == [
        "user",
        "assistant",
        "tool_call",
        "tool_result",
        "reasoning",
        "assistant",
    ]


def test_to_messages_preserves_tool_payloads():
    items = [
        ToolCallItem(agent_name="a", tool_name="search", arguments={"q": "x"}, call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="search", output="hit", call_id="c1"),
    ]
    msgs = to_messages(items)
    assert msgs[0]["arguments"] == {"q": "x"}
    assert msgs[1]["output"] == "hit"
    # Call ids round-trip too.
    assert msgs[0]["call_id"] == "c1"
    assert msgs[1]["call_id"] == "c1"


def test_filter_items_finds_new_kinds():
    items = [
        UserMessageItem(agent_name="user", content="hi"),
        TurnContextItem(agent_name="a", model="m"),
        TurnContextItem(agent_name="a", model="m2"),
    ]
    ctxs = filter_items(items, kind="turn_context")
    assert len(ctxs) == 2
    assert all(it.kind == "turn_context" for it in ctxs)


# ---------------------------------------------------------------------------
# pair_approvals — strict call_id matching
# ---------------------------------------------------------------------------


def test_pair_approvals_matches_by_call_id():
    items = [
        ApprovalRequestItem(agent_name="a", tool_name="shell", call_id="c1"),
        ApprovalRequestItem(agent_name="a", tool_name="shell", call_id="c2"),
        ApprovalDecisionItem(agent_name="a", tool_name="shell", call_id="c2", approved=False),
        ApprovalDecisionItem(agent_name="a", tool_name="shell", call_id="c1", approved=True),
    ]
    pairs = pair_approvals(items)
    matched = {req.call_id: dec.approved for req, dec in pairs if dec is not None}
    assert matched == {"c1": True, "c2": False}


def test_pair_approvals_returns_none_for_unmatched():
    items = [ApprovalRequestItem(agent_name="a", tool_name="shell", call_id="c1")]
    pairs = pair_approvals(items)
    assert len(pairs) == 1
    assert pairs[0][1] is None


def test_pair_approvals_does_not_fall_through_to_tool_name():
    # A request with call_id "c1" must NOT pair with a decision that
    # carries no call_id, even if the tool_name matches.
    items = [
        ApprovalRequestItem(agent_name="a", tool_name="shell", call_id="c1"),
        ApprovalDecisionItem(agent_name="a", tool_name="shell", call_id="", approved=True),
    ]
    pairs = pair_approvals(items)
    assert pairs[0][1] is None


def test_pair_approvals_ignores_decisions_with_no_matching_request():
    items = [
        ApprovalDecisionItem(agent_name="a", tool_name="shell", call_id="orphan"),
    ]
    pairs = pair_approvals(items)
    assert pairs == []


def test_pair_approvals_each_decision_only_used_once():
    items = [
        ApprovalRequestItem(agent_name="a", tool_name="shell", call_id="c1"),
        ApprovalRequestItem(agent_name="a", tool_name="shell", call_id="c1"),
        ApprovalDecisionItem(agent_name="a", tool_name="shell", call_id="c1", approved=True),
    ]
    pairs = pair_approvals(items)
    # The single decision binds to the first request; the second is unpaired.
    assert pairs[0][1] is not None and pairs[0][1].approved is True
    assert pairs[1][1] is None


def test_pair_tool_calls_still_works_for_legacy_pairing():
    # Sanity: the original helper still works after our changes.
    items = [
        ToolCallItem(agent_name="a", tool_name="search", call_id="c1"),
        ToolOutputItem(agent_name="a", tool_name="search", output="hit", call_id="c1"),
    ]
    pairs = pair_tool_calls(items)
    assert len(pairs) == 1
    assert pairs[0][1].output == "hit"
