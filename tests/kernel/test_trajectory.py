"""Tests for brain.kernel.trajectory.TrajectoryCompressor."""

from __future__ import annotations

import pytest

from brain.kernel.compaction import STRUCTURED_SUMMARY_PREFIX
from brain.kernel.items import (
    HandoffItem,
    MessageItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)
from brain.kernel.trajectory import (
    CompressedTrajectory,
    TrajectoryCompressor,
    items_to_plain_text,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _u(text: str) -> UserMessageItem:
    return UserMessageItem(agent_name="user", content=text)


def _a(text: str) -> MessageItem:
    return MessageItem(agent_name="agent", content=text)


def _tc(name: str, call_id: str, **args) -> ToolCallItem:
    return ToolCallItem(
        agent_name="agent",
        tool_name=name,
        arguments=args,
        call_id=call_id,
    )


def _to(name: str, call_id: str, payload: str) -> ToolOutputItem:
    return ToolOutputItem(
        agent_name="agent",
        tool_name=name,
        output=payload,
        call_id=call_id,
    )


class _StubSummarizer:
    def __init__(self, text: str = "User explored X; resolved Y; pending Z."):
        self.text = text
        self.calls = 0
        self.last_payload = None

    def summarize(self, messages):
        self.calls += 1
        self.last_payload = list(messages)
        return self.text


# ---------------------------------------------------------------------------
# Threshold gating
# ---------------------------------------------------------------------------


class TestThresholdGating:
    def test_below_threshold_is_passthrough(self):
        c = TrajectoryCompressor(_StubSummarizer(), min_items_to_compress=10)
        items = [_u("hi"), _a("yo"), _u("more"), _a("ok")]
        result = c.compress(items)
        assert result.items_after == result.items_before == 4
        assert result.summary_text == ""
        assert "below_threshold" in result.notes
        assert result.changed is False

    def test_empty_input(self):
        c = TrajectoryCompressor(_StubSummarizer(), min_items_to_compress=1)
        result = c.compress([])
        assert result.items_before == 0
        assert result.items_after == 0
        assert result.changed is False

    def test_does_not_mutate_input(self):
        original = [_u("hi"), *[_a(f"x{i}") for i in range(10)], _u("bye"), _a("ok")]
        snapshot = list(original)
        c = TrajectoryCompressor(_StubSummarizer())
        c.compress(original)
        assert original == snapshot


# ---------------------------------------------------------------------------
# Compression — happy paths
# ---------------------------------------------------------------------------


class TestCompressionHappyPath:
    def _long_run(self) -> list:
        """First user prompt + 8 user/assistant exchanges."""
        items = [_u("initial prompt")]
        for i in range(8):
            items.append(_a(f"reply{i}"))
            items.append(_u(f"followup{i}"))
        items.append(_a("final answer"))
        return items

    def test_summary_replaces_middle(self):
        summariser = _StubSummarizer("middle stuff")
        c = TrajectoryCompressor(summariser, keep_recent_turns=2)
        items = self._long_run()
        result = c.compress(items)
        assert summariser.calls == 1
        assert result.summary_text == "middle stuff"
        assert result.items_after < result.items_before
        assert result.changed is True

    def test_summary_uses_reference_only_wrapping(self):
        c = TrajectoryCompressor(_StubSummarizer("body"), keep_recent_turns=2)
        result = c.compress(self._long_run())
        synth = next(
            i
            for i in result.items
            if isinstance(i, MessageItem) and STRUCTURED_SUMMARY_PREFIX in (i.content or "")
        )
        assert "REFERENCE ONLY" in synth.content
        assert "Do not re-answer" in synth.content
        assert "body" in synth.content

    def test_first_user_message_preserved(self):
        c = TrajectoryCompressor(_StubSummarizer(), keep_recent_turns=2)
        items = self._long_run()
        result = c.compress(items)
        first = next(i for i in result.items if isinstance(i, UserMessageItem))
        assert first.content == "initial prompt"

    def test_recent_tail_preserved_intact(self):
        c = TrajectoryCompressor(_StubSummarizer(), keep_recent_turns=2)
        items = self._long_run()
        result = c.compress(items)
        # The last user message before the final assistant reply must survive.
        last_user = [i for i in result.items if isinstance(i, UserMessageItem)][-1]
        assert last_user.content == "followup7"
        # The final assistant reply must survive untouched.
        last_msg = [
            i
            for i in result.items
            if isinstance(i, MessageItem) and STRUCTURED_SUMMARY_PREFIX not in (i.content or "")
        ][-1]
        assert last_msg.content == "final answer"

    def test_short_run_no_middle_passes_through(self):
        c = TrajectoryCompressor(
            _StubSummarizer(),
            keep_recent_turns=8,
            min_items_to_compress=2,
        )
        items = [_u("a"), _a("b"), _u("c"), _a("d")]
        result = c.compress(items)
        assert "no_middle_to_compress" in result.notes
        assert result.changed is False


# ---------------------------------------------------------------------------
# Tool-pair preservation
# ---------------------------------------------------------------------------


class TestToolPairPreservation:
    def test_tool_call_and_output_stay_together_in_tail(self):
        items = [
            _u("start"),
            _a("padding1"),
            _u("padding2"),
            _a("padding3"),
            _u("padding4"),
            _a("padding5"),
            _u("do the thing"),
            _tc("vault_search", "call1", q="foo"),
            _to("vault_search", "call1", "[hit1]"),
            _a("done"),
        ]
        c = TrajectoryCompressor(
            _StubSummarizer(),
            keep_recent_turns=1,
            min_items_to_compress=5,
        )
        result = c.compress(items)
        # The protected tail must include both the ToolCallItem and its
        # paired ToolOutputItem.
        tail_call_ids = [
            i.call_id for i in result.items if isinstance(i, (ToolCallItem, ToolOutputItem))
        ]
        assert tail_call_ids.count("call1") == 2

    def test_tool_pair_in_middle_is_summarised(self):
        items = [
            _u("start"),
            _tc("dead_tool", "mid", x=1),
            _to("dead_tool", "mid", "junk"),
            _a("ack"),
            _u("more padding"),
            _a("ok"),
            _u("more padding 2"),
            _a("ok2"),
            _u("recent prompt"),
            _a("recent reply"),
        ]
        summariser = _StubSummarizer("dead tool was called")
        c = TrajectoryCompressor(
            summariser,
            keep_recent_turns=2,
            min_items_to_compress=5,
        )
        result = c.compress(items)
        # Dead tool pair must not appear in the compressed transcript
        # (call_id "mid" disappears entirely).
        for item in result.items:
            if isinstance(item, (ToolCallItem, ToolOutputItem)):
                assert item.call_id != "mid"
        assert "dead tool was called" in result.summary_text


# ---------------------------------------------------------------------------
# Summariser failure fallback
# ---------------------------------------------------------------------------


class TestSummariserFailure:
    def _items(self) -> list:
        items = [_u("intro")]
        for i in range(6):
            items.append(_a(f"r{i}"))
            items.append(_u(f"q{i}"))
        items.append(_a("final"))
        return items

    def test_exception_falls_back_to_placeholder(self):
        class _Boom:
            def summarize(self, _):
                raise RuntimeError("nope")

        c = TrajectoryCompressor(_Boom(), keep_recent_turns=2)
        result = c.compress(self._items())
        assert result.summary_text == ""
        assert any("summarizer_failed" in n for n in result.notes)
        # Placeholder marker must be present and the run shorter than before.
        joined = "\n".join(i.content for i in result.items if isinstance(i, MessageItem))
        assert "trajectory middle dropped" in joined
        assert result.items_after < result.items_before

    def test_empty_summary_falls_back_to_placeholder(self):
        c = TrajectoryCompressor(_StubSummarizer(""), keep_recent_turns=2)
        result = c.compress(self._items())
        assert any("summarizer_returned_empty" in n for n in result.notes)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class TestValidation:
    def test_keep_recent_must_be_positive(self):
        with pytest.raises(ValueError):
            TrajectoryCompressor(_StubSummarizer(), keep_recent_turns=0)

    def test_min_items_must_be_positive(self):
        with pytest.raises(ValueError):
            TrajectoryCompressor(_StubSummarizer(), min_items_to_compress=0)


# ---------------------------------------------------------------------------
# items_to_plain_text
# ---------------------------------------------------------------------------


class TestItemsToPlainText:
    def test_renders_user_assistant_pairs(self):
        items = [_u("hi"), _a("hello")]
        out = items_to_plain_text(items)
        assert out == [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]

    def test_renders_tool_call_with_arg_keys(self):
        items = [_tc("search", "1", query="x", top_k=5)]
        out = items_to_plain_text(items)
        assert out == [{"role": "tool_call", "content": "search(query, top_k)"}]

    def test_renders_tool_output_truncated(self):
        long_payload = "y" * 1000
        items = [_to("search", "1", long_payload)]
        out = items_to_plain_text(items)
        assert out[0]["role"] == "tool"
        assert out[0]["content"].endswith("…")
        assert len(out[0]["content"]) <= 501

    def test_skips_handoff_and_other_bookkeeping(self):
        items = [
            _u("hi"),
            HandoffItem(agent_name="a", from_agent="a", to_agent="b"),
            _a("ok"),
        ]
        out = items_to_plain_text(items)
        assert [r["role"] for r in out] == ["user", "assistant"]


# ---------------------------------------------------------------------------
# Round-trip
# ---------------------------------------------------------------------------


class TestRoundTrip:
    def test_compressed_trajectory_dataclass_exposes_changed(self):
        ct = CompressedTrajectory(items=[], items_before=10, items_after=4)
        assert ct.changed is True
        ct2 = CompressedTrajectory(items=[], items_before=4, items_after=4)
        assert ct2.changed is False
