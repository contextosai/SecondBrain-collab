"""Tests for the kernel → karma ledger recorder."""

from __future__ import annotations

import pytest

from brain.antahkarana.karma.models import KarmaEntry
from brain.kernel.karma_session import KarmaRecordingHooks, record_run_to_karma
from brain.kernel.run_context import RunContext
from brain.kernel.run_result import RunResult


def _ctx(prompt: str | None = None) -> RunContext:
    ctx = RunContext(agent_name="t")
    if prompt is not None:
        ctx.metadata["initial_prompt"] = prompt
    return ctx


class _FakeLedger:
    """Records every karma entry written."""

    def __init__(self, fail: bool = False) -> None:
        self.entries: list[KarmaEntry] = []
        self.fail = fail

    def record(self, entry: KarmaEntry) -> None:
        if self.fail:
            raise RuntimeError("disk full")
        self.entries.append(entry)


# ---------------------------------------------------------------------------
# KarmaRecordingHooks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_call_recorded_as_karma_entry():
    ledger = _FakeLedger()
    hooks = KarmaRecordingHooks(ledger)
    await hooks.on_tool_start(_ctx(), "agent", "search", {"q": "x"})
    await hooks.on_tool_end(_ctx(), "agent", "search", {"hits": [1, 2]})
    assert len(ledger.entries) == 1
    e = ledger.entries[0]
    assert e.action_type == "tool_call"
    assert "search" in e.input_summary
    assert "hits" in e.output_summary
    assert e.outcome == "success"
    assert e.confidence == 1.0


@pytest.mark.asyncio
async def test_tool_call_with_no_result_recorded_as_no_result():
    ledger = _FakeLedger()
    hooks = KarmaRecordingHooks(ledger)
    await hooks.on_tool_start(_ctx(), "a", "t", {})
    await hooks.on_tool_end(_ctx(), "a", "t", None)
    assert ledger.entries[0].outcome == "no_result"
    assert ledger.entries[0].confidence == 0.0


@pytest.mark.asyncio
async def test_run_end_recorded_as_query_entry():
    ledger = _FakeLedger()
    hooks = KarmaRecordingHooks(ledger)
    ctx = _ctx(prompt="user asked X")
    await hooks.on_run_end(ctx, "agent", "the answer")
    assert len(ledger.entries) == 1
    e = ledger.entries[0]
    assert e.action_type == "query"
    assert "user asked X" in e.input_summary
    assert e.output_summary == "the answer"
    assert e.outcome == "success"


@pytest.mark.asyncio
async def test_run_end_with_no_output_recorded_as_no_output():
    ledger = _FakeLedger()
    hooks = KarmaRecordingHooks(ledger)
    await hooks.on_run_end(_ctx(), "agent", None)
    assert ledger.entries[0].outcome == "no_output"


@pytest.mark.asyncio
async def test_record_tools_disabled_skips_tool_entries():
    ledger = _FakeLedger()
    hooks = KarmaRecordingHooks(ledger, record_tools=False)
    await hooks.on_tool_start(_ctx(), "a", "t", {})
    await hooks.on_tool_end(_ctx(), "a", "t", "ok")
    assert ledger.entries == []


@pytest.mark.asyncio
async def test_record_runs_disabled_skips_run_entries():
    ledger = _FakeLedger()
    hooks = KarmaRecordingHooks(ledger, record_runs=False)
    await hooks.on_run_end(_ctx(), "a", "out")
    assert ledger.entries == []


@pytest.mark.asyncio
async def test_ledger_failure_suppressed_by_default():  # test-ok: smoke/integration coverage, see surrounding context
    ledger = _FakeLedger(fail=True)
    hooks = KarmaRecordingHooks(ledger)
    # Should not raise.
    await hooks.on_run_end(_ctx(), "a", "x")


@pytest.mark.asyncio
async def test_ledger_failure_propagates_when_suppression_disabled():
    ledger = _FakeLedger(fail=True)
    hooks = KarmaRecordingHooks(ledger, suppress_errors=False)
    with pytest.raises(RuntimeError, match="disk full"):
        await hooks.on_run_end(_ctx(), "a", "x")


@pytest.mark.asyncio
async def test_custom_confidence_fn_applied():
    ledger = _FakeLedger()
    captured = []

    def conf_fn(success: bool, payload: dict) -> float:
        captured.append((success, payload["tool"]))
        return 0.42

    hooks = KarmaRecordingHooks(ledger, confidence_fn=conf_fn)
    await hooks.on_tool_start(_ctx(), "a", "search", {"q": "x"})
    await hooks.on_tool_end(_ctx(), "a", "search", "result")
    assert ledger.entries[0].confidence == 0.42
    assert captured == [(True, "search")]


@pytest.mark.asyncio
async def test_summaries_truncated_for_long_outputs():
    ledger = _FakeLedger()
    hooks = KarmaRecordingHooks(ledger)
    huge = "x" * 5000
    await hooks.on_tool_start(_ctx(), "a", "t", {})
    await hooks.on_tool_end(_ctx(), "a", "t", huge)
    assert len(ledger.entries[0].output_summary) <= 400


# ---------------------------------------------------------------------------
# record_run_to_karma
# ---------------------------------------------------------------------------


def test_record_run_to_karma_success_path():
    ledger = _FakeLedger()
    ctx = _ctx(prompt="hi")
    result = RunResult(final_output="answer", last_agent="echo")
    entry = record_run_to_karma(ledger, ctx, result)
    assert entry is not None
    assert entry.outcome == "success"
    assert entry.regret is False
    assert entry.input_summary == "hi"
    assert entry.output_summary == "answer"


def test_record_run_to_karma_failure_marks_regret():
    ledger = _FakeLedger()
    result = RunResult(error="output_guardrail_tripped:deny")
    entry = record_run_to_karma(ledger, _ctx(), result)
    assert entry.outcome.startswith("failure:")
    assert entry.regret is True


def test_record_run_to_karma_tripped_guardrail_marks_lesson():
    from brain.kernel.guardrails import (
        GuardrailResult,
        OutputGuardrail,
        OutputGuardrailRunResult,
    )

    ledger = _FakeLedger()
    g = OutputGuardrail(fn=lambda c, a, o: GuardrailResult(tripwire_triggered=True), name="deny")
    result = RunResult(
        final_output="x",
        output_guardrail_results=[
            OutputGuardrailRunResult(
                guardrail=g,
                agent_name="a",
                agent_output="x",
                result=GuardrailResult(tripwire_triggered=True),
            )
        ],
    )
    entry = record_run_to_karma(ledger, _ctx(), result)
    assert entry.regret is True
    assert "deny" in (entry.lesson or "")


def test_record_run_to_karma_explicit_confidence_used():
    ledger = _FakeLedger()
    entry = record_run_to_karma(ledger, _ctx(), RunResult(final_output="x"), confidence=0.7)
    assert entry.confidence == 0.7


def test_record_run_to_karma_ledger_failure_returns_none_when_suppressed():
    ledger = _FakeLedger(fail=True)
    entry = record_run_to_karma(ledger, _ctx(), RunResult(final_output="x"))
    assert entry is None


def test_record_run_to_karma_ledger_failure_raises_when_unsuppressed():
    ledger = _FakeLedger(fail=True)
    with pytest.raises(RuntimeError, match="disk full"):
        record_run_to_karma(ledger, _ctx(), RunResult(final_output="x"), suppress_errors=False)
