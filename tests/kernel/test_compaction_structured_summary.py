"""Tests for the structured "REFERENCE ONLY" summary wrapping."""

from __future__ import annotations

from brain.kernel.compaction import (
    STRUCTURED_SUMMARY_PREFIX,
    SummarizeStrategy,
    format_structured_summary,
)


class _FakeSummarizer:
    def __init__(self, text: str = "User asked about X; we did Y; pending Z."):
        self.text = text
        self.calls = 0

    def summarize(self, messages):
        self.calls += 1
        return self.text


def _messages(n: int = 10) -> list[dict]:
    msgs: list[dict] = [{"role": "system", "content": "sys"}]
    for i in range(n):
        msgs.append({"role": "user", "content": f"q{i}"})
        msgs.append({"role": "assistant", "content": f"a{i}"})
    return msgs


# ---------------------------------------------------------------------------
# format_structured_summary
# ---------------------------------------------------------------------------


class TestFormatStructuredSummary:
    def test_wraps_with_reference_only_prefix(self):
        out = format_structured_summary("we discussed pricing")
        assert out.startswith(STRUCTURED_SUMMARY_PREFIX)
        assert "we discussed pricing" in out

    def test_appends_section_reminder_when_missing(self):
        out = format_structured_summary("free-form summary")
        assert "Resolved Questions" in out
        assert "Pending Work" in out
        assert "Active Task" in out

    def test_does_not_duplicate_section_reminder(self):
        body = "Resolved Questions: A.\nPending Work: B.\nActive Task: C."
        out = format_structured_summary(body)
        # The reminder line should not be appended a second time.
        assert out.count("best-effort") == 0
        assert "Resolved Questions: A." in out
        assert "Active Task: C." in out

    def test_empty_summary_returns_empty(self):
        assert format_structured_summary("") == ""
        assert format_structured_summary("   ") == ""


# ---------------------------------------------------------------------------
# SummarizeStrategy with structured_summary flag
# ---------------------------------------------------------------------------


class TestSummarizeStrategyStructured:
    def test_default_strategy_uses_legacy_prefix(self):
        strat = SummarizeStrategy(keep_recent=2, summarizer=_FakeSummarizer())
        result = strat.compact(_messages(5))
        synth = next(
            m for m in result.messages if m.get("role") == "system" and m["content"].startswith("[")
        )
        # Legacy default prefix, NOT the structured one.
        assert STRUCTURED_SUMMARY_PREFIX not in synth["content"]
        assert "Earlier conversation summary" in synth["content"]

    def test_structured_strategy_uses_reference_only_prefix(self):
        strat = SummarizeStrategy(
            keep_recent=2,
            summarizer=_FakeSummarizer(),
            structured_summary=True,
        )
        result = strat.compact(_messages(5))
        synth = next(
            m
            for m in result.messages
            if m.get("role") == "system" and STRUCTURED_SUMMARY_PREFIX in m.get("content", "")
        )
        assert STRUCTURED_SUMMARY_PREFIX in synth["content"]
        assert "REFERENCE ONLY" in synth["content"]
        assert "Do not re-answer" in synth["content"]

    def test_structured_strategy_preserves_summary_body(self):
        summariser = _FakeSummarizer("User wants quarterly report by Friday.")
        strat = SummarizeStrategy(
            keep_recent=2,
            summarizer=summariser,
            structured_summary=True,
        )
        result = strat.compact(_messages(5))
        contents = "\n".join(
            str(m.get("content", "")) for m in result.messages if m.get("role") == "system"
        )
        assert "User wants quarterly report by Friday." in contents

    def test_structured_strategy_preserves_tail_messages(self):
        strat = SummarizeStrategy(
            keep_recent=2,
            summarizer=_FakeSummarizer(),
            structured_summary=True,
        )
        msgs = _messages(5)
        result = strat.compact(msgs)
        # Recent tail (q4 / a4) must still be present.
        tail_texts = [
            m.get("content") for m in result.messages if m.get("role") in ("user", "assistant")
        ]
        assert "q4" in tail_texts or "a4" in tail_texts

    def test_structured_strategy_summariser_failure_falls_back(self):
        class _Boom:
            def summarize(self, _messages):
                raise RuntimeError("nope")

        strat = SummarizeStrategy(
            keep_recent=2,
            summarizer=_Boom(),
            structured_summary=True,
        )
        result = strat.compact(_messages(5))
        # Fallback path runs; no structured prefix is present.
        joined = "\n".join(str(m.get("content", "")) for m in result.messages)
        assert STRUCTURED_SUMMARY_PREFIX not in joined
        assert any("summarizer_failed" in note for note in result.notes)
