"""Regression: a model that keeps calling tools without answering must still
produce a response (forced final synthesis) and must not over-search.

Reproduces the live `sb chat` failure where gemini-flash looped local_search
~10×/turn, burned ~150k tokens, and never answered "what should I develop now?".
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from brain.agent.harness import CHAT_TOOL_CONVERGENCE_CAP, AgentHarness
from brain.agent.tool_outcomes import ToolExecutionResult
from brain.providers.base import ProviderResult, ToolCall


class _Tools:
    permission_mode = SimpleNamespace(value="ask")

    def __init__(self):
        self.tools = {"local_search": MagicMock(metadata={}, idempotent=True)}

    def available_tool_schemas(self, web_mode: str):
        return [{"name": "local_search"}]

    def run(self, name, arguments):
        if name == "get_context_pack":
            return {"context_pack": {"query": "q", "relevant_facts": []}}
        raise KeyError(name)

    def safety_class_label(self, name, arguments=None):
        return "READ_ONLY"

    def is_write_call(self, name, arguments):
        return False


class _LoopingProvider:
    """Keeps calling local_search whenever tools are offered; only answers when
    tools are withheld (the forced-synthesis pass with tool_choice='none')."""

    def __init__(self):
        self.tool_iterations = 0
        self.synth_calls = 0

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        if tools:
            self.tool_iterations += 1
            return ProviderResult(
                tool_calls=[
                    ToolCall(
                        id=f"c{self.tool_iterations}",
                        name="local_search",
                        arguments={"query": f"q{self.tool_iterations}"},
                    )
                ]
            )
        self.synth_calls += 1
        return ProviderResult(text="Here is my synthesized answer from the gathered notes.")


def _harness(provider) -> AgentHarness:
    h = AgentHarness(
        provider=provider,
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=12,  # ample budget; convergence cap should bite first
        governance=None,
    )

    def _exec(call, state, *, web_mode, budget, tool_timeout_cap_s):
        return ToolExecutionResult(
            call_id=call.id, tool_name=call.name, output={"chunks": []}, elapsed_ms=1
        )

    h._bounded_executor.execute = _exec  # type: ignore[method-assign]
    return h


def test_over_searching_model_still_answers_via_forced_synthesis():
    provider = _LoopingProvider()
    harness = _harness(provider)
    result = harness.run_turn(
        session_id="s1",
        history=[],
        user_message="what should I be developing now?",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    # The user gets a real answer, not a dead-end "max steps" message.
    assert "synthesized answer" in result.text
    assert result.terminal_reason in ("converged", "synthesized")
    # Forced synthesis happened exactly once (tools withheld).
    assert provider.synth_calls == 1


def test_convergence_cap_bounds_tool_iterations():
    provider = _LoopingProvider()
    harness = _harness(provider)
    harness.run_turn(
        session_id="s1",
        history=[],
        user_message="what should I be developing now?",
        top_k=3,
        web_mode="off",
        show_citations=False,
    )
    # It stopped searching at the convergence cap, not the full max_steps budget.
    assert provider.tool_iterations <= CHAT_TOOL_CONVERGENCE_CAP


def test_stale_tool_results_are_trimmed_between_iterations():
    """Older tool results shrink to a stub; the most recent stay full; pairing
    (tool_call_id) is preserved and the pass is idempotent (#token-blowup fix)."""
    from brain.agent.harness import (
        TOOL_RESULT_RECENT_FULL,
        TOOL_RESULT_STALE_MAX_CHARS,
        AgentHarness,
    )

    h = AgentHarness.__new__(AgentHarness)  # pure-method check, no full construction
    big = "X" * 5000
    messages: list[dict] = []
    for i in range(6):
        messages.append(
            {"role": "assistant_tool_calls", "tool_calls": [{"id": f"c{i}", "name": "s"}]}
        )
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": big})

    h._compact_stale_tool_results(messages)
    tool_msgs = [m for m in messages if m.get("role") == "tool"]
    lens = [len(m["content"]) for m in tool_msgs]

    # Most recent N kept full; older ones trimmed near the cap.
    assert lens[-TOOL_RESULT_RECENT_FULL:] == [5000] * TOOL_RESULT_RECENT_FULL
    assert all(n <= TOOL_RESULT_STALE_MAX_CHARS + 80 for n in lens[:-TOOL_RESULT_RECENT_FULL])
    # Pairing preserved (no orphaned tool messages) + idempotent.
    assert all(m.get("tool_call_id") for m in tool_msgs)
    before = list(lens)
    h._compact_stale_tool_results(messages)
    assert [len(m["content"]) for m in tool_msgs] == before
