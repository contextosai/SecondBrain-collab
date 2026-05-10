from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from brain.agent.callbacks import NullCallbacks
from brain.agent.harness import AgentHarness
from brain.agent.loop_guard import AgentLoopGuard
from brain.agent.tool_outcomes import ToolFailure
from brain.providers.base import ProviderResult, ToolCall


def test_loop_guard_warns_then_blocks_repeated_tool_signature() -> None:
    guard = AgentLoopGuard(max_repeats=3)
    calls = [ToolCall(id="call-1", name="local_search", arguments={"query": "same"})]

    assert guard.observe_tool_calls(calls, step=1) is None
    warning = guard.observe_tool_calls(
        [ToolCall(id="call-2", name="local_search", arguments={"query": "same"})],
        step=2,
    )
    blocked = guard.observe_tool_calls(
        [ToolCall(id="call-3", name="local_search", arguments={"query": "same"})],
        step=3,
    )

    assert warning is not None
    assert warning.status == "warning"
    assert blocked is not None
    assert blocked.status == "blocked"
    assert blocked.repeat_count == 3


def test_harness_stops_repeated_tool_cycle_before_third_execution() -> None:
    class _Tools:
        permission_mode = SimpleNamespace(value="normal")

        def __init__(self) -> None:
            self.tools = {"local_search": MagicMock(idempotent=True, metadata={})}

        def available_tool_schemas(self, web_mode: str):
            _ = web_mode
            return []

        def _get_tool_safety_class(self, name: str) -> str:
            _ = name
            return "READ_ONLY"

        def run(self, name: str, arguments: dict):
            _ = arguments
            if name == "get_context_pack":
                return {"context_pack": {"query": "same", "relevant_facts": []}}
            raise AssertionError(f"unexpected direct tool call: {name}")

    class _Provider:
        def __init__(self) -> None:
            self.calls = 0

        def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
            _ = (messages, tools, tool_choice, stream, timeout_s)
            self.calls += 1
            return ProviderResult(
                tool_calls=[
                    ToolCall(
                        id=f"call-{self.calls}",
                        name="local_search",
                        arguments={"query": "same"},
                    )
                ]
            )

    class _Callbacks(NullCallbacks):
        def __init__(self) -> None:
            self.loop_warnings: list[dict[str, object]] = []

        def on_loop_warning(self, payload: dict[str, object]) -> None:
            self.loop_warnings.append(payload)

    provider = _Provider()
    callbacks = _Callbacks()
    harness = AgentHarness(
        provider=provider,
        tools=_Tools(),
        event_log=MagicMock(),
        max_steps=6,
        callbacks=callbacks,
    )

    executed: list[str] = []

    def _fake_execute(call, state, *, web_mode, budget, tool_timeout_cap_s):
        _ = (state, web_mode, budget, tool_timeout_cap_s)
        executed.append(call.id)
        return ToolFailure(
            call_id=call.id,
            tool_name=call.name,
            error="transient failure",
            retryable=True,
            elapsed_ms=1,
        )

    harness._bounded_executor.execute = _fake_execute  # type: ignore[method-assign]

    result = harness.run_turn(
        session_id="sess_loop_guard",
        history=[],
        user_message="search until you find it",
        top_k=0,
        web_mode="off",
        show_citations=False,
        runtime_provider="test",
        runtime_model="test-model",
    )

    assert provider.calls == 3
    assert executed == ["call-1", "call-2"]
    assert result.terminal_reason == "loop_guard"
    assert "repeated the same tool-call cycle" in result.text
    assert [item["status"] for item in callbacks.loop_warnings] == ["warning", "blocked"]
