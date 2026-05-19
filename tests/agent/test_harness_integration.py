"""Integration-style tests: tool scheduler wave shapes + replay-safe ordering."""

from __future__ import annotations

from hashlib import sha256
from unittest.mock import MagicMock

from brain.agent.callbacks import NullCallbacks
from brain.agent.harness import AgentHarness
from brain.agent.replay_control import ReplayControl
from brain.agent.tool_scheduler import ToolScheduler
from brain.agent_harness import AgentRunTraceStore
from brain.contracts import FunctionToolSpec as ToolSpec
from brain.policies import PermissionMode
from brain.providers.base import ProviderResult, ToolCall
from brain.runtime import ToolResult


class _ValidationSpyCallbacks(NullCallbacks):
    def __init__(self) -> None:
        self.validation_errors: list[tuple[str, list[str], int]] = []

    def on_tool_validation_error(self, tool_name: str, errors: list[str], attempt: int) -> None:
        self.validation_errors.append((tool_name, list(errors), attempt))


def _spec(name: str, safety: str = "READ_ONLY", resource_keys: list[str] | None = None):
    s = MagicMock()
    s.safety_class = MagicMock(value=safety)
    s.metadata = {}
    if resource_keys is not None:
        s.metadata = {"resource_keys": list(resource_keys)}
    return name, s


def test_scheduler_groups_read_only_parallel_wave():
    """Multiple READ_ONLY tools with disjoint resource keys share one parallel wave."""
    sched = ToolScheduler()
    calls = [
        ToolCall(id="1", name="read_a", arguments={}),
        ToolCall(id="2", name="read_b", arguments={}),
    ]
    reg = MagicMock()
    reg._get_tool_safety_class = lambda n: "READ_ONLY"
    reg.tools = dict(
        [
            _spec("read_a", resource_keys=["vault:a"]),
            _spec("read_b", resource_keys=["vault:b"]),
        ]
    )
    waves = sched.schedule(calls, reg, parallel_enabled=True)
    assert len(waves) == 1
    assert waves[0].parallel is True
    assert len(waves[0].calls) == 2


def test_replay_control_skips_duplicate_after_success():
    rc = ReplayControl()
    spec = MagicMock()
    spec.idempotent = True

    call = ToolCall(id="c1", name="idempotent_tool", arguments={"q": 1})
    skip, _ = rc.should_skip(call.name, call.arguments, spec)
    assert skip is False
    rc.record_success(call.name, call.arguments, spec)
    skip2, reason = rc.should_skip(call.name, call.arguments, spec)
    assert skip2 is True
    assert "duplicate" in reason.lower()


def test_harness_refreshes_tool_schemas_after_tool_search_activation():
    class _DeferredRegistry:
        permission_mode = PermissionMode.ASK

        def __init__(self) -> None:
            self.tools = {
                "tool_search": ToolSpec(
                    name="tool_search",
                    description="Activate deferred tools.",
                    parameters={
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                    fn=None,
                )
            }
            self._deferred_tools = {
                "apple_reminders": ToolSpec(
                    name="apple_reminders",
                    description="List reminders.",
                    parameters={"type": "object", "properties": {}},
                    fn=None,
                )
            }

        def available_tool_schemas(self, web_mode: str):
            _ = web_mode
            return [spec.schema() for spec in self.tools.values()]

        def _get_tool_safety_class(self, name: str) -> str:
            _ = name
            return "READ_ONLY"

        def run(self, name: str, arguments: dict[str, object]):
            _ = arguments
            if name == "get_context_pack":
                return {"context_pack": {"query": "today", "relevant_facts": []}}
            raise AssertionError(f"unexpected direct tool call: {name}")

        def run_with_context(
            self,
            name: str,
            arguments: dict[str, object],
            *,
            run_context,
            confirm_write: bool = False,
        ) -> ToolResult:
            _ = (run_context, confirm_write)
            if name == "tool_search":
                assert arguments == {"query": "select:apple_reminders"}
                self.tools["apple_reminders"] = self._deferred_tools.pop("apple_reminders")
                return ToolResult(
                    tool_name="tool_search",
                    status="ok",
                    output={"activated": ["apple_reminders"], "available_now": True},
                )
            if name == "apple_reminders":
                return ToolResult(
                    tool_name="apple_reminders",
                    status="ok",
                    output={"items": [{"title": "ship chat fix"}]},
                )
            raise AssertionError(f"unexpected tool call: {name}")

    class _Provider:
        def __init__(self) -> None:
            self.calls = 0
            self.seen_tool_names: list[list[str]] = []

        def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
            _ = (messages, tool_choice, stream, timeout_s)
            self.seen_tool_names.append(sorted(tool["name"] for tool in tools))
            if self.calls == 0:
                self.calls += 1
                return ProviderResult(
                    tool_calls=[
                        ToolCall(
                            id="ts1",
                            name="tool_search",
                            arguments={"query": "select:apple_reminders"},
                        )
                    ]
                )
            if self.calls == 1:
                assert "apple_reminders" in self.seen_tool_names[-1]
                self.calls += 1
                return ProviderResult(
                    tool_calls=[ToolCall(id="ar1", name="apple_reminders", arguments={})]
                )
            self.calls += 1
            return ProviderResult(text="done")

    provider = _Provider()
    harness = AgentHarness(
        provider=provider,
        tools=_DeferredRegistry(),
        event_log=MagicMock(),
        max_steps=4,
    )

    result = harness.run_turn(
        session_id="sess_deferred_refresh",
        history=[],
        user_message="what should I finish today?",
        top_k=0,
        web_mode="off",
        show_citations=False,
        runtime_provider="test",
        runtime_model="test-model",
    )

    assert provider.seen_tool_names == [
        ["tool_search"],
        ["apple_reminders", "tool_search"],
        ["apple_reminders", "tool_search"],
    ]
    assert result.text == "done"


def test_harness_validation_denials_are_not_replay_successes():
    class _Registry:
        permission_mode = PermissionMode.ASK

        def __init__(self) -> None:
            self.executions = 0
            self.tools = {
                "needs_query": ToolSpec(
                    name="needs_query",
                    description="Requires a query argument.",
                    parameters={
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                    fn=None,
                    idempotent=True,
                )
            }

        def available_tool_schemas(self, web_mode: str):
            _ = web_mode
            return [spec.schema() for spec in self.tools.values()]

        def _get_tool_safety_class(self, name: str) -> str:
            _ = name
            return "READ_ONLY"

        def run(self, name: str, arguments: dict[str, object]):
            _ = arguments
            if name == "get_context_pack":
                return {"context_pack": {"query": "missing query", "relevant_facts": []}}
            raise AssertionError(f"unexpected direct tool call: {name}")

        def run_with_context(
            self,
            name: str,
            arguments: dict[str, object],
            *,
            run_context,
            confirm_write: bool = False,
        ) -> ToolResult:
            _ = (name, arguments, run_context, confirm_write)
            self.executions += 1
            raise AssertionError("invalid tool call should not execute")

    class _Provider:
        name = "test"

        def __init__(self) -> None:
            self.calls = 0

        def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
            _ = (messages, tools, tool_choice, stream, timeout_s)
            self.calls += 1
            if self.calls <= 2:
                return ProviderResult(
                    tool_calls=[ToolCall(id=f"bad-{self.calls}", name="needs_query", arguments={})]
                )
            return ProviderResult(text="done")

    registry = _Registry()
    provider = _Provider()
    callbacks = _ValidationSpyCallbacks()
    harness = AgentHarness(
        provider=provider,
        tools=registry,
        event_log=MagicMock(),
        callbacks=callbacks,
        max_steps=4,
    )

    result = harness.run_turn(
        session_id="sess_validation_replay",
        history=[],
        user_message="please call the validation tool with missing input twice",
        top_k=0,
        web_mode="off",
        show_citations=False,
        runtime_provider="test",
        runtime_model="test-model",
    )

    assert result.text == "done"
    assert provider.calls == 3
    assert registry.executions == 0
    assert len(callbacks.validation_errors) == 2
    assert [item[2] for item in callbacks.validation_errors] == [1, 1]


def test_harness_can_persist_direct_agent_run_trace(tmp_path):
    class _Registry:
        permission_mode = PermissionMode.ASK
        tools = {}

        def available_tool_schemas(self, web_mode: str):
            _ = web_mode
            return []

        def run(self, name: str, arguments: dict[str, object]):
            _ = arguments
            if name == "get_context_pack":
                return {
                    "context_pack": {
                        "query": "trace me",
                        "constraints": ["cite local evidence"],
                        "relevant_facts": [
                            {
                                "source_anchor": "vault/trace.md#L1",
                                "content": "Traceable fact.",
                            }
                        ],
                    }
                }
            raise AssertionError(f"unexpected direct tool call: {name}")

    class _Provider:
        name = "trace-provider"

        def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
            _ = (messages, tools, tool_choice, stream, timeout_s)
            return ProviderResult(text="traced", input_tokens=9, output_tokens=4)

    event_log = MagicMock()
    event_log.log_chat_message.return_value = 1
    harness = AgentHarness(
        provider=_Provider(),
        tools=_Registry(),
        event_log=event_log,
        max_steps=2,
        trace_state_dir=tmp_path / "state",
        trace_surface="direct_test",
        trace_runner_kind="agentic",
    )

    result = harness.run_turn(
        session_id="sess_direct_trace",
        history=[],
        user_message="trace me",
        top_k=0,
        web_mode="off",
        show_citations=False,
        runtime_provider="trace-provider",
        runtime_model="trace-model",
    )

    traces = AgentRunTraceStore(tmp_path / "state").list()
    assert result.text == "traced"
    assert len(traces) == 1
    trace = traces[0]
    assert trace.task_run is not None
    assert trace.task_run.status.value == "completed"
    assert trace.task_run.metadata["source"] == "direct_test"
    assert trace.task_contract is not None
    assert trace.task_run.task_contract is not None
    assert trace.task_contract.objective == "trace me"
    assert trace.task_contract.constraints == ["cite local evidence"]
    assert trace.task_contract.success_criteria == [
        "final_response_non_empty",
        "respect_runtime_budget",
        "ground_response_in_compiled_context",
    ]
    assert trace.task_contract.source_context_refs == ["vault/trace.md#L1"]
    assert trace.metadata["replay_coverage"]["task_contract"] is True
    assert trace.metadata["replay_coverage"]["verification_receipt"] is True
    assert trace.verification_plan is not None
    assert trace.verification_result is not None
    assert trace.task_run.verification_plan is not None
    assert trace.task_run.verification_result is not None
    assert trace.verification_result.status.value == "pass"
    assert {check.name for check in trace.verification_result.checks} == {
        "final_response_non_empty",
        "terminal_event_recorded",
        "generated_text_redacted",
        "context_refs_preserved",
    }
    assert trace.context_budget is not None
    assert trace.context_budget.used_input_tokens == 9
    assert [event.event_type for event in trace.events] == [
        "agent.turn_started",
        "agent.task_contract",
        "agent.context_compiled",
        "agent.budget_assigned",
        "agent.output_composed",
        "agent.completed",
    ]
    context_event = next(
        event for event in trace.events if event.event_type == "agent.context_compiled"
    )
    assert context_event.payload["raw_context_included"] is False
    assert context_event.payload["context_refs"] == ["vault/trace.md#L1"]
    output_event = next(
        event for event in trace.events if event.event_type == "agent.output_composed"
    )
    assert output_event.payload["raw_response_included"] is False
    assert output_event.payload["response_length"] == len("traced")
    assert output_event.payload["response_sha256"] == sha256(b"traced").hexdigest()
    completed_event = trace.events[-1]
    assert completed_event.event_type == "agent.completed"
    assert completed_event.summary == "final response completed"
    assert "text" not in completed_event.payload
    assert completed_event.payload["raw_response_included"] is False
    assert completed_event.payload["response_sha256"] == sha256(b"traced").hexdigest()
    assert trace.metadata["replay_coverage"]["raw_response_excluded_from_completed"] is True
