"""Tests for harness improvements: context budget alignment, parallel caps, tool OTEL hooks."""

from __future__ import annotations

import concurrent.futures
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from brain.agent.harness import AgentHarness, TurnResult
from brain.agent.tool_outcomes import ToolExecutionResult
from brain.agent.tool_scheduler import ToolWave
from brain.context.compaction import (
    DEFAULT_CONTEXT_WARNING_BUDGET,
    ContextWarningTracker,
    get_effective_budget,
)
from brain.providers.base import ProviderResult, ToolCall


def _make_harness(**kwargs):
    from brain.providers.base import LLMProvider

    class FakeProv(LLMProvider):
        def generate(self, messages, tools, **kw):
            return ProviderResult(text="done")

    mock_tools = MagicMock()
    mock_tools.available_tool_schemas.return_value = []
    mock_tools.tools = {}
    mock_event_log = MagicMock()
    mock_event_log.log_chat_message.return_value = "msg_id"
    mock_event_log.log_action.return_value = None
    mock_event_log.log_event.return_value = None
    return AgentHarness(
        provider=FakeProv(),
        tools=mock_tools,
        event_log=mock_event_log,
        **kwargs,
    )


def test_context_budget_defaults_match_compaction_fallback():
    h = _make_harness()
    assert h._context_budget == DEFAULT_CONTEXT_WARNING_BUDGET


def test_context_windows_used_like_get_effective_budget():
    windows = {"custom-model": 100_000}
    h = _make_harness(context_windows=windows)
    h._context_budget = get_effective_budget("custom-model", h._context_windows)
    assert h._context_budget == 80_000


def test_context_warning_uses_model_budget_not_arbitrary_200k():
    """Warnings at 80%/95% should use get_effective_budget scale, not a hardcoded 200k."""
    windows = {"m": 100_000}
    budget = get_effective_budget("m", windows)
    assert budget == 80_000
    tracker = ContextWarningTracker()
    # 81% of 80k — should warn
    w = tracker.check(int(budget * 0.81), budget)
    assert w is not None
    assert w.budget == budget


def test_semantic_selector_custom_score_fn():
    from brain.agent.tool_selector import SemanticToolSelector

    schemas = [
        {"name": "a", "description": "alpha", "parameters": {"type": "object", "properties": {}}},
        {"name": "b", "description": "beta", "parameters": {"type": "object", "properties": {}}},
        {"name": "c", "description": "gamma", "parameters": {"type": "object", "properties": {}}},
    ]

    def score_fn(q: str, tool_schemas: list) -> dict[str, float]:
        return {"a": 0.1, "b": 0.9, "c": 0.5}

    sel = SemanticToolSelector(max_tools=2, score_fn=score_fn)
    r = sel.select("q", schemas)
    names = {_s["name"] for _s in r.selected}
    assert "b" in names
    assert len(r.selected) <= 2


def test_parallel_thread_pool_uses_worker_cap():
    """ThreadPoolExecutor for a parallel wave should not exceed parallel_tool_max_workers."""
    recorded: list[int] = []

    class RecordingExecutor:
        def __init__(self, max_workers=None, **kwargs):
            recorded.append(int(max_workers or 1))
            self._ex = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers, **kwargs)

        def __enter__(self):
            return self._ex.__enter__()

        def __exit__(self, *a):
            return self._ex.__exit__(*a)

    from brain.agent.turn_budget import TurnBudget
    from brain.agent.turn_state import TurnRuntimeState

    cap = 3
    h = _make_harness(parallel_tool_max_workers=cap, parallel_enabled=True)
    h._context_warning_tracker = None
    h._reflection_engine.should_reflect = MagicMock(return_value=False)

    # Twelve READ_ONLY calls with distinct names → one parallel wave
    calls = [ToolCall(id=f"c{i}", name=f"read_{i}", arguments={}) for i in range(12)]
    wave = ToolWave(calls=calls, parallel=True)
    h._scheduler.schedule = MagicMock(return_value=[wave])

    def fake_gen(**kwargs):
        return ProviderResult(
            text="",
            tool_calls=calls,
            input_tokens=1,
            output_tokens=1,
        )

    h._generate_with_span = fake_gen  # type: ignore[method-assign]

    def fake_exec(**kwargs):
        call = kwargs["call"]
        return ToolExecutionResult(
            call_id=call.id,
            tool_name=call.name,
            output={"ok": True},
            elapsed_ms=0,
        )

    h._exec_call_v2 = fake_exec  # type: ignore[method-assign]

    state = TurnRuntimeState(session_id="s", budget=TurnBudget.create(timeout_s=60, max_steps=3))
    messages: list = [{"role": "user", "content": "hi"}]

    with patch("brain.agent.harness.concurrent.futures.ThreadPoolExecutor", RecordingExecutor):
        h._execute_turn_loop_v2(
            state=state,
            messages=messages,
            web_mode="off",
            resolved_model="m",
            user_message="hi",
        )

    assert recorded and recorded[0] == cap


def test_run_turn_sets_context_budget_from_resolved_model():
    h = _make_harness(context_windows={"resolved-m": 50_000})
    prep = SimpleNamespace(
        resolved_model="resolved-m",
        prompt_render_hash="h",
        messages=[{"role": "user", "content": "x"}],
        context_pack={},
        context_hash="c",
    )
    h._turn_preparer.prepare = MagicMock(return_value=prep)  # type: ignore[method-assign]
    h._load_memory_context = MagicMock(
        return_value=SimpleNamespace(formatted_text="", preferences=[])
    )
    h.tools.run = MagicMock(return_value={"context_pack": {}})

    def _loop(**kwargs):
        kwargs["state"].final_text = "ok"
        kwargs["state"].terminal_reason = "end_turn"

    h._execute_turn_loop_v2 = _loop  # type: ignore[method-assign]
    h._finalizer.finalize = MagicMock(return_value=TurnResult(text="ok"))  # type: ignore[method-assign]

    h.run_turn(
        session_id="sid",
        history=[],
        user_message="hi",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    assert h._context_budget == get_effective_budget("resolved-m", h._context_windows)


def test_low_signal_turn_skips_context_prefetch_and_tools():
    h = _make_harness()
    captured: dict[str, object] = {}

    def _generate(messages, tools, **kwargs):
        captured["messages"] = messages
        captured["tools"] = tools
        captured["kwargs"] = kwargs
        return ProviderResult(text="done")

    h.provider.generate = _generate  # type: ignore[method-assign]
    h._load_memory_context = MagicMock(side_effect=AssertionError("memory should be skipped"))
    h.tools.run = MagicMock(side_effect=AssertionError("context pack should be skipped"))
    h.tools.available_tool_schemas = MagicMock(
        side_effect=AssertionError("tool schemas should be skipped")
    )

    result = h.run_turn(
        session_id="sid",
        history=[{"role": "assistant", "content": "prior project context"}],
        user_message="hi",
        top_k=3,
        web_mode="off",
        show_citations=False,
        skill_context="large injected skill context",
    )

    assert result.text == "done"
    h._load_memory_context.assert_not_called()
    h.tools.run.assert_not_called()
    h.tools.available_tool_schemas.assert_not_called()
    assert captured["tools"] == []
    assert captured["kwargs"]["tool_choice"] == "none"
    rendered = "\n".join(str(message.get("content", "")) for message in captured["messages"])
    assert "prior project context" not in rendered
    assert "large injected skill context" not in rendered
    assert "Available tools" not in str(captured["messages"][0].get("content", ""))


def test_contextual_turn_keeps_context_prefetch_and_tools():
    h = _make_harness()
    h._load_memory_context = MagicMock(
        return_value=SimpleNamespace(formatted_text="", preferences=[])
    )
    h.tools.run = MagicMock(return_value={"context_pack": {}})
    h.tools.available_tool_schemas = MagicMock(return_value=[])

    result = h.run_turn(
        session_id="sid",
        history=[],
        user_message="find my project notes",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )

    assert result.text == "done"
    h._load_memory_context.assert_called_once()
    h.tools.run.assert_called_once()
    h.tools.available_tool_schemas.assert_called_once_with(web_mode="off")


@pytest.mark.parametrize(
    "model,windows,expected",
    [
        ("x", {"x": 100_000}, 80_000),
        (None, {"x": 100_000}, DEFAULT_CONTEXT_WARNING_BUDGET),
    ],
)
def test_get_effective_budget_table(model, windows, expected):
    assert get_effective_budget(model, windows) == expected
