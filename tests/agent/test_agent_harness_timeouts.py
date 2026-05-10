"""Regression tests for AgentHarness timeout handling."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from brain.agent.harness import AgentHarness
from brain.providers.base import ProviderResult, ToolCall


def test_run_turn_skips_repeated_non_retryable_superpower_failures():
    """Non-retryable tool failure blocks the tool for the rest of the turn."""

    class _Tools:
        permission_mode = SimpleNamespace(value="plan")

        def __init__(self):
            self.tools = {
                "superpower_generate": MagicMock(
                    metadata={"tool_timeout_s": 20, "retry_on_timeout": False},
                    idempotent=True,
                )
            }

        def available_tool_schemas(self, web_mode: str):
            return []

        def run(self, name: str, arguments: dict):
            if name == "get_context_pack":
                return {"context_pack": {"query": "build this", "relevant_facts": []}}
            raise KeyError(name)

    class _Provider:
        def __init__(self):
            self.calls = 0

        def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
            if self.calls == 0:
                self.calls += 1
                return ProviderResult(
                    tool_calls=[
                        ToolCall(id="tc1", name="superpower_generate", arguments={"task": "a"})
                    ]
                )
            if self.calls == 1:
                self.calls += 1
                return ProviderResult(
                    tool_calls=[
                        ToolCall(id="tc2", name="superpower_generate", arguments={"task": "b"})
                    ]
                )
            return ProviderResult(text="fallback to internal tools")

    harness = AgentHarness(
        provider=_Provider(),
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=4,
    )

    seen_calls: list[str] = []
    from brain.agent.tool_outcomes import ToolFailure as _ToolFailure

    def _fake_execute(call, state, *, web_mode, budget, tool_timeout_cap_s):
        seen_calls.append(call.name)
        return _ToolFailure(
            call_id=call.id,
            tool_name=call.name,
            error=f"Tool '{call.name}' timed out after 20s",
            retryable=False,
            elapsed_ms=20_000,
        )

    harness._bounded_executor.execute = _fake_execute  # type: ignore[method-assign]

    result = harness.run_turn(
        session_id="sess_repeat",
        history=[],
        user_message="use claude code to build this",
        top_k=0,
        web_mode="off",
        show_citations=False,
        runtime_provider="test",
        runtime_model="test-model",
    )

    # Only the first call executes; second is blocked because tool is non-retryable
    assert seen_calls == ["superpower_generate"]
    assert result.text == "fallback to internal tools"


def test_tool_timeout_cap_reads_metadata():
    """_tool_timeout_cap() respects per-tool metadata."""
    tools = MagicMock()
    tools.tools = {
        "superpower_generate": MagicMock(metadata={"tool_timeout_s": 20, "retry_on_timeout": False})
    }
    harness = AgentHarness(provider=MagicMock(), tools=tools, event_log=MagicMock())

    assert harness._tool_timeout_cap("superpower_generate") == 20.0
    assert harness._tool_timeout_cap("local_search") == 45.0  # default
