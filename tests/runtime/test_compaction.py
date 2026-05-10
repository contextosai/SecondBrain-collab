"""Tests for brain.runtime.compaction."""

from __future__ import annotations

import pytest

from brain.errors import TokenBudgetExceededError
from brain.kernel.events import CompactionTriggered, EventBus
from brain.runtime.compaction import (
    CompactionEntry,
    CompactionResult,
    Compactor,
    HeuristicCompactor,
    LLMCompactor,
    compact_history,
    estimate_tokens,
    with_compaction_retry,
)


# ---------------------------------------------------------------------------
# estimate_tokens / message text extraction
# ---------------------------------------------------------------------------


def test_estimate_tokens_for_empty_string() -> None:
    assert estimate_tokens("") == 0


def test_estimate_tokens_min_one() -> None:
    assert estimate_tokens("hi") >= 1


def test_estimate_tokens_scales_with_length() -> None:
    long = "a" * 4000
    assert estimate_tokens(long) >= 1000


# ---------------------------------------------------------------------------
# CompactionEntry
# ---------------------------------------------------------------------------


def test_compaction_entry_renders_as_system_message() -> None:
    entry = CompactionEntry(
        summary="condensed",
        summarised_count=3,
        before_tokens=500,
        after_tokens=120,
        role_breakdown={"user": 2, "assistant": 1},
        reason="context_overflow",
    )
    msg = entry.to_message()
    assert msg["role"] == "system"
    assert msg["content"].startswith("[compaction]")
    assert "condensed" in msg["content"]
    md = msg["metadata"]
    assert md["kind"] == "compaction"
    assert md["summarised_count"] == 3
    assert md["before_tokens"] == 500
    assert md["after_tokens"] == 120
    assert md["role_breakdown"] == {"user": 2, "assistant": 1}


# ---------------------------------------------------------------------------
# HeuristicCompactor
# ---------------------------------------------------------------------------


def test_heuristic_compactor_produces_bullets() -> None:
    compactor = HeuristicCompactor()
    out = compactor.compact(
        [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "world"},
        ],
        reason="overflow",
    )
    assert "- user: hello" in out
    assert "- assistant: world" in out


def test_heuristic_compactor_truncates_long_lines() -> None:
    compactor = HeuristicCompactor(snippet_chars=20)
    long_text = "x" * 200
    out = compactor.compact([{"role": "user", "content": long_text}], reason="r")
    # 20 chars max minus the ellipsis substitution.
    assert "xxxxxxxxxxxxxxxxxxx…" in out


def test_heuristic_compactor_handles_empty_messages() -> None:
    compactor = HeuristicCompactor()
    out = compactor.compact([], reason="any")
    assert "empty compaction" in out


def test_heuristic_compactor_extracts_anthropic_block_text() -> None:
    compactor = HeuristicCompactor()
    out = compactor.compact(
        [{"role": "user", "content": [{"type": "text", "text": "block-text"}]}],
        reason="r",
    )
    assert "block-text" in out


def test_heuristic_compactor_satisfies_protocol() -> None:
    assert isinstance(HeuristicCompactor(), Compactor)


# ---------------------------------------------------------------------------
# compact_history
# ---------------------------------------------------------------------------


def _msg(role: str, text: str) -> dict:
    return {"role": role, "content": text}


def test_compact_history_returns_unchanged_when_within_budget() -> None:
    history = [_msg("user", "hi"), _msg("assistant", "hello")]
    result = compact_history(history, max_tokens=10_000)
    assert result.fit is True
    assert result.entry is None
    assert result.history == history


def test_compact_history_summarises_middle_and_keeps_recent() -> None:
    # Budget chosen so that the compaction summary + kept tail fit comfortably,
    # so absorption loop does not eat the recent messages.
    history = [_msg("system", "you are helpful")]
    history += [_msg("user" if i % 2 == 0 else "assistant", "x" * 200) for i in range(8)]
    history += [_msg("user", "final question")]

    result = compact_history(history, max_tokens=350, kept_recent=2)
    assert isinstance(result, CompactionResult)
    assert result.entry is not None
    assert result.history[0]["role"] == "system"  # original system retained
    # The system + compaction + tail structure.
    compaction_msg = result.history[1]
    assert compaction_msg["role"] == "system"
    assert compaction_msg["content"].startswith("[compaction]")
    # Last message should still be the recent "final question".
    assert result.history[-1]["content"] == "final question"


def test_compact_history_fit_true_when_compaction_succeeds() -> None:
    history = [_msg("user" if i % 2 == 0 else "assistant", "y" * 200) for i in range(10)]
    result = compact_history(history, max_tokens=300, kept_recent=2)
    assert result.entry is not None
    # The result history should fit within max_tokens.
    total = sum(estimate_tokens(m["content"]) for m in result.history)
    assert total <= 300
    assert result.fit is True


def test_compact_history_absorbs_recent_when_still_overflowing() -> None:
    # Even with kept_recent=4, if every message is huge, the loop should
    # peel messages out of the tail into the digest until budget is met.
    history = [_msg("user", "z" * 4000) for _ in range(6)]
    result = compact_history(history, max_tokens=200, kept_recent=4)
    assert result.entry is not None
    # We absorbed at least some recent messages.
    assert result.entry.summarised_count >= 1


def test_compact_history_records_role_breakdown() -> None:
    history = [_msg("system", "sys")]
    history += [_msg("user", "u" * 400) for _ in range(3)]
    history += [_msg("assistant", "a" * 400) for _ in range(3)]
    history += [_msg("user", "tail")]
    result = compact_history(history, max_tokens=100, kept_recent=1)
    assert result.entry is not None
    breakdown = dict(result.entry.role_breakdown)
    assert breakdown.get("user", 0) >= 1
    assert breakdown.get("assistant", 0) >= 1


def test_compact_history_zero_max_tokens_raises() -> None:
    with pytest.raises(ValueError):
        compact_history([_msg("user", "x")], max_tokens=0)


def test_compact_history_uses_supplied_compactor() -> None:
    class TaggingCompactor:
        def compact(self, messages, *, reason):
            return f"<<TAG/{len(messages)}/{reason}>>"

    history = [_msg("user", "x" * 400) for _ in range(6)]
    result = compact_history(
        history, max_tokens=100, kept_recent=2, compactor=TaggingCompactor()
    )
    assert result.entry is not None
    assert "<<TAG/" in result.history[0]["content"]
    assert "/context_overflow>>" in result.history[0]["content"]


def test_compact_history_custom_token_counter() -> None:
    # Word-based counter — every message becomes >100 tokens of "tokens".
    def word_counter(text: str) -> int:
        return max(1, len(text.split()))

    history = [_msg("user", "word " * 50) for _ in range(5)]
    result = compact_history(
        history, max_tokens=20, kept_recent=1, token_counter=word_counter
    )
    assert result.entry is not None


def test_compact_history_preserves_leading_system_message() -> None:
    history = [_msg("system", "rules")]
    history += [_msg("user", "x" * 400) for _ in range(5)]
    result = compact_history(history, max_tokens=100, kept_recent=1)
    assert result.history[0] == _msg("system", "rules")


# ---------------------------------------------------------------------------
# with_compaction_retry
# ---------------------------------------------------------------------------


def test_retry_passes_through_when_no_overflow() -> None:
    calls: list[list] = []

    def call(*, messages):
        calls.append(messages)
        return "ok"

    history = [_msg("user", "hi")]
    result = with_compaction_retry(call, history, max_tokens=1000)
    assert result == "ok"
    assert len(calls) == 1


def test_retry_compacts_and_retries_on_overflow() -> None:
    captured_messages: list[list] = []

    def call(*, messages):
        captured_messages.append(list(messages))
        if len(captured_messages) == 1:
            raise TokenBudgetExceededError("overflow", current_tokens=10_000, max_tokens=8_000)
        return "ok"

    history = [_msg("user" if i % 2 == 0 else "assistant", "x" * 400) for i in range(8)]
    result = with_compaction_retry(
        call, history, max_tokens=200, kept_recent=2
    )
    assert result == "ok"
    assert len(captured_messages) == 2
    # Second call had a compacted message inserted.
    assert any(
        isinstance(m.get("content"), str) and m["content"].startswith("[compaction]")
        for m in captured_messages[1]
    )


def test_retry_emits_compaction_triggered_event() -> None:
    bus = EventBus()
    received: list = []
    bus.subscribe(received.append, event_types=[CompactionTriggered])

    def call(*, messages):
        if len(received) == 0:
            raise TokenBudgetExceededError("overflow", current_tokens=10_000, max_tokens=200)
        return "ok"

    history = [_msg("user", "x" * 600) for _ in range(5)]
    with_compaction_retry(
        call,
        history,
        max_tokens=200,
        kept_recent=1,
        event_bus=bus,
        run_id="run-test",
    )
    assert len(received) == 1
    event = received[0]
    assert isinstance(event, CompactionTriggered)
    assert event.run_id == "run-test"
    assert event.before_tokens > 0
    assert event.reason == "context_overflow"


def test_retry_reraises_when_second_call_still_overflows() -> None:
    def call(*, messages):
        raise TokenBudgetExceededError("still", current_tokens=99, max_tokens=10)

    history = [_msg("user", "x" * 400) for _ in range(5)]
    with pytest.raises(TokenBudgetExceededError):
        with_compaction_retry(call, history, max_tokens=10, kept_recent=1)


def test_retry_passes_extra_kwargs_through() -> None:
    seen: dict = {}

    def call(*, messages, tools, tool_choice):
        seen["messages"] = messages
        seen["tools"] = tools
        seen["tool_choice"] = tool_choice
        return "ok"

    history = [_msg("user", "hi")]
    with_compaction_retry(
        call,
        history,
        max_tokens=1000,
        extra_kwargs={"tools": [{"name": "search"}], "tool_choice": "auto"},
    )
    assert seen["tools"] == [{"name": "search"}]
    assert seen["tool_choice"] == "auto"


# ---------------------------------------------------------------------------
# LLMCompactor
# ---------------------------------------------------------------------------


class _FakeProvider:
    def __init__(self, text: str = "summary"):
        self._text = text
        self.calls: list = []

    def generate(self, *, messages, tools, tool_choice, stream, timeout_s):
        self.calls.append({"messages": messages, "tools": tools})

        class _Result:
            def __init__(self, text):
                self.text = text

        return _Result(self._text)


def test_llm_compactor_returns_provider_text() -> None:
    provider = _FakeProvider(text="bullet summary")
    compactor = LLMCompactor(provider)
    out = compactor.compact(
        [_msg("user", "hi"), _msg("assistant", "hello")],
        reason="overflow",
    )
    assert out == "bullet summary"
    assert len(provider.calls) == 1


def test_llm_compactor_falls_back_when_provider_raises() -> None:
    class _BoomProvider:
        def generate(self, **_kwargs):
            raise RuntimeError("rate-limited")

    compactor = LLMCompactor(_BoomProvider())
    out = compactor.compact([_msg("user", "hi")], reason="overflow")
    # Heuristic fallback used.
    assert "user: hi" in out


def test_llm_compactor_falls_back_on_empty_response() -> None:
    compactor = LLMCompactor(_FakeProvider(text=""))
    out = compactor.compact([_msg("user", "hi")], reason="overflow")
    assert "user: hi" in out


def test_llm_compactor_honours_max_input_chars_truncation() -> None:
    provider = _FakeProvider(text="ok")
    compactor = LLMCompactor(provider, max_input_chars=40)
    huge = "x" * 5000
    compactor.compact([_msg("user", huge)], reason="r")
    # Provider call user-content includes truncated transcript.
    user_content = provider.calls[0]["messages"][1]["content"]
    assert "…" in user_content


def test_llm_compactor_satisfies_protocol() -> None:
    assert isinstance(LLMCompactor(_FakeProvider()), Compactor)
