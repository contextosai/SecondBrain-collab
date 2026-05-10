"""Tests for brain.kernel.run_context — RunContext, RunBudget, SafetyMode."""

from __future__ import annotations

import time


from brain.kernel.run_context import (
    LocaleCode,
    RunBudget,
    RunContext,
    SafetyMode,
)


# ---------------------------------------------------------------------------
# RunBudget
# ---------------------------------------------------------------------------


def test_run_budget_defaults():
    b = RunBudget()
    assert b.max_tool_calls == 20
    assert b.tool_calls_used == 0
    assert not b.budget_exceeded()


def test_run_budget_tool_calls_exceeded():
    b = RunBudget(max_tool_calls=3)
    b.tool_calls_used = 3
    assert b.budget_exceeded()


def test_run_budget_remaining():
    b = RunBudget(max_tool_calls=5)
    b.tool_calls_used = 2
    assert b.remaining_tool_calls() == 3


def test_run_budget_to_dict():
    b = RunBudget(max_tool_calls=10, max_prompt_tokens=1000)
    d = b.to_dict()
    assert d["max_tool_calls"] == 10
    assert d["max_prompt_tokens"] == 1000
    assert "tool_calls_used" in d


def test_run_budget_latency_exceeded():
    b = RunBudget(max_latency_ms=100)
    b.latency_ms_used = 101.0
    assert b.budget_exceeded()


# ---------------------------------------------------------------------------
# RunContext construction
# ---------------------------------------------------------------------------


def test_run_context_create_defaults():
    ctx = RunContext.create()
    assert ctx.run_id.startswith("run_")
    assert len(ctx.trace_id) == 32
    assert ctx.agent_name == "default"
    assert ctx.safety_mode == SafetyMode.NORMAL
    assert ctx.locale == LocaleCode.EN_US
    assert ctx.metadata == {}


def test_run_context_create_kwargs():
    ctx = RunContext.create(
        agent_name="travel",
        intent="plan Paris trip",
        user_sid="user_xyz",
        session_id="sess_abc",
        safety_mode=SafetyMode.SAFE,
        locale=LocaleCode.EN_IN,
        metadata={"source": "cli"},
    )
    assert ctx.agent_name == "travel"
    assert ctx.intent == "plan Paris trip"
    assert ctx.user_sid == "user_xyz"
    assert ctx.session_id == "sess_abc"
    assert ctx.safety_mode == SafetyMode.SAFE
    assert ctx.locale == LocaleCode.EN_IN
    assert ctx.metadata["source"] == "cli"


def test_run_context_unique_ids():
    ctx1 = RunContext.create()
    ctx2 = RunContext.create()
    assert ctx1.run_id != ctx2.run_id
    assert ctx1.trace_id != ctx2.trace_id


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_elapsed_ms_increases():
    ctx = RunContext.create()
    t1 = ctx.elapsed_ms()
    time.sleep(0.01)
    t2 = ctx.elapsed_ms()
    assert t2 > t1


def test_next_span_id_increments():
    ctx = RunContext.create()
    s1 = ctx.next_span_id()
    s2 = ctx.next_span_id()
    assert s1 != s2
    assert "_s0001" in s1
    assert "_s0002" in s2


def test_is_safe_mode():
    ctx_normal = RunContext.create(safety_mode=SafetyMode.NORMAL)
    assert not ctx_normal.is_safe_mode()

    ctx_safe = RunContext.create(safety_mode=SafetyMode.SAFE)
    assert ctx_safe.is_safe_mode()

    ctx_strict = RunContext.create(safety_mode=SafetyMode.STRICT)
    assert ctx_strict.is_safe_mode()


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------


def test_to_dict_keys():
    ctx = RunContext.create(agent_name="meeting-copilot", intent="extract actions")
    d = ctx.to_dict()
    required = {
        "run_id",
        "trace_id",
        "session_id",
        "user_sid",
        "agent_name",
        "intent",
        "locale",
        "safety_mode",
        "budget",
        "created_at_iso",
        "elapsed_ms",
        "metadata",
    }
    assert required <= set(d.keys())
    assert d["agent_name"] == "meeting-copilot"
    assert d["safety_mode"] == "normal"
    assert isinstance(d["budget"], dict)


def test_to_dict_is_json_serialisable():
    import json

    ctx = RunContext.create(agent_name="test")
    d = ctx.to_dict()
    json.dumps(d)  # must not raise
