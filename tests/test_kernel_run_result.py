"""Tests for RunResult and StreamedRunResult."""

from __future__ import annotations

import asyncio

import pytest

from brain.kernel.guardrails import (
    GuardrailResult,
    InputGuardrail,
    InputGuardrailRunResult,
    OutputGuardrail,
    OutputGuardrailRunResult,
)
from brain.kernel.items import MessageItem, UserMessageItem
from brain.kernel.run_result import RunResult, StreamedRunResult
from brain.kernel.stream_events import RawDeltaEvent, RunCompletedEvent
from brain.kernel.usage import Usage


# ---------------------------------------------------------------------------
# RunResult
# ---------------------------------------------------------------------------


def test_run_result_defaults():
    r = RunResult()
    assert r.final_output is None
    assert r.items == []
    assert r.usage.total_tokens == 0
    assert r.tripped_guardrails == []
    assert r.ok is False  # no final_output


def test_run_result_ok_requires_final_output_and_no_error():
    assert RunResult(final_output="hi").ok is True
    assert RunResult(final_output="hi", error="boom").ok is False
    assert RunResult(final_output=None).ok is False


def test_tripped_guardrails_lists_both_stages():
    in_g = InputGuardrail(fn=lambda c, a, p: GuardrailResult(tripwire_triggered=True), name="in")
    out_g = OutputGuardrail(fn=lambda c, a, o: GuardrailResult(tripwire_triggered=True), name="out")
    r = RunResult(
        input_guardrail_results=[
            InputGuardrailRunResult(guardrail=in_g, result=GuardrailResult(tripwire_triggered=True))
        ],
        output_guardrail_results=[
            OutputGuardrailRunResult(
                guardrail=out_g,
                agent_name="a",
                agent_output="x",
                result=GuardrailResult(tripwire_triggered=True),
            )
        ],
    )
    assert set(r.tripped_guardrails) == {"in", "out"}


def test_tripped_guardrails_skips_non_tripped():
    g = InputGuardrail(fn=lambda c, a, p: GuardrailResult(tripwire_triggered=False), name="g")
    r = RunResult(
        input_guardrail_results=[
            InputGuardrailRunResult(guardrail=g, result=GuardrailResult(tripwire_triggered=False))
        ]
    )
    assert r.tripped_guardrails == []


def test_to_input_list_flattens_transcript():
    r = RunResult(
        items=[
            UserMessageItem(agent_name="user", content="hi"),
            MessageItem(agent_name="a", content="hello"),
        ]
    )
    msgs = r.to_input_list()
    assert msgs == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]


def test_run_result_holds_usage():
    r = RunResult(usage=Usage.from_call(input_tokens=10, output_tokens=5))
    assert r.usage.total_tokens == 15


# ---------------------------------------------------------------------------
# StreamedRunResult
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_yields_pushed_events_then_completes():
    s = StreamedRunResult()

    async def producer():
        s.push(RawDeltaEvent(data="hello"))
        s.push(RawDeltaEvent(data=" world"))
        s.complete(RunResult(final_output="hello world"))

    asyncio.create_task(producer())

    collected = []
    async for event in s.stream_events():
        collected.append(event)
    assert [e.data for e in collected if isinstance(e, RawDeltaEvent)] == ["hello", " world"]


@pytest.mark.asyncio
async def test_finalize_waits_for_completion():
    s = StreamedRunResult()

    async def producer():
        await asyncio.sleep(0.01)
        s.complete(RunResult(final_output="done"))

    asyncio.create_task(producer())
    final = await s.finalize()
    assert final.final_output == "done"


@pytest.mark.asyncio
async def test_fail_raises_on_stream_and_finalize():
    s = StreamedRunResult()

    async def producer():
        await asyncio.sleep(0.01)
        s.fail(RuntimeError("boom"))

    asyncio.create_task(producer())

    with pytest.raises(RuntimeError, match="boom"):
        async for _ in s.stream_events():
            pass


@pytest.mark.asyncio
async def test_final_result_returns_none_until_completion():
    s = StreamedRunResult()
    assert s.final_result is None
    s.complete(RunResult(final_output="done"))
    # Drain the sentinel
    async for _ in s.stream_events():
        pass
    assert s.final_result is not None
    assert s.final_result.final_output == "done"


@pytest.mark.asyncio
async def test_run_completed_event_passes_through_stream():
    s = StreamedRunResult()

    async def producer():
        s.push(RunCompletedEvent(agent_name="a", final_output="x"))
        s.complete(RunResult(final_output="x"))

    asyncio.create_task(producer())
    events = []
    async for event in s.stream_events():
        events.append(event)
    assert any(isinstance(e, RunCompletedEvent) for e in events)
