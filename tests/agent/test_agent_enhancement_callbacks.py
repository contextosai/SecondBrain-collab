"""Tests for agent harness callback, runtime, and provider enhancement wiring."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from brain.agent.callbacks import NullCallbacks

pytestmark = [pytest.mark.integration]


class TestNewCallbacks:
    def test_null_callbacks_has_new_methods(self):
        cb = NullCallbacks()
        cb.on_context_compacted(10, 5, 500)
        cb.on_tool_validation_error("my_tool", ["missing arg"], 1)
        cb.on_tool_selected(60, 20, "query")
        cb.on_step_progress("step_1", "desc", "running", 0)
        cb.on_loop_warning({"status": "warning"})
        assert cb.on_write_confirm("write_file", {"path": "demo.txt"}, diff="preview") is False

    def test_logging_callbacks_records_events(self):
        from brain.agent.callbacks import LoggingCallbacks

        cb = LoggingCallbacks()
        cb.on_context_compacted(10, 5, 500)
        cb.on_tool_validation_error("t", ["e"], 1)
        cb.on_tool_selected(60, 20, "q")
        cb.on_step_progress("s1", "d", "completed", 0)
        cb.on_loop_warning({"status": "blocked"})
        events = cb.get_events()
        types = [e["type"] for e in events]
        assert "context_compacted" in types
        assert "tool_validation_error" in types
        assert "tool_selected" in types
        assert "step_progress" in types
        assert "loop_warning" in types

    def test_composite_callbacks_forwards_write_diff(self):
        from brain.agent.callbacks import CompositeCallbacks

        captured: dict[str, object] = {}

        class _ApproveWithDiff:
            def on_write_confirm(self, tool_name, arguments, *, diff=None):  # noqa: ANN001
                captured["tool_name"] = tool_name
                captured["arguments"] = arguments
                captured["diff"] = diff
                return True

        cb = CompositeCallbacks([_ApproveWithDiff()])
        assert cb.on_write_confirm("write_file", {"path": "demo.txt"}, diff="preview") is True
        assert captured == {
            "tool_name": "write_file",
            "arguments": {"path": "demo.txt"},
            "diff": "preview",
        }


class TestAgentHarnessNewParams:
    def _make_harness(self, **kwargs):
        from brain.agent.harness import AgentHarness
        from brain.agent.tools import AgentToolRegistry
        from brain.providers.base import LLMProvider, ProviderResult

        class FakeProv(LLMProvider):
            def generate(self, messages, tools, **kw):
                return ProviderResult(text="done")

        mock_tools = MagicMock(spec=AgentToolRegistry)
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

    def test_default_params(self):
        h = self._make_harness()
        assert h._tool_validator is not None  # enabled by default
        assert h._tool_selector is None  # disabled by default
        assert h._auto_compact is True

    def test_enable_semantic_selection(self):
        h = self._make_harness(enable_semantic_selection=True, max_tools_per_turn=15)
        assert h._tool_selector is not None
        assert h._tool_selector.max_tools == 15

    def test_disable_tool_validation(self):
        h = self._make_harness(enable_tool_validation=False)
        assert h._tool_validator is None

    def test_disable_auto_compact(self):
        h = self._make_harness(auto_compact=False)
        assert h._compactor is None


class TestAgenticRuntimeCallbacks:
    def test_accepts_callbacks_param(self):
        from brain.agent.agentic import AgenticRuntime

        cb = NullCallbacks()
        rt = AgenticRuntime(callbacks=cb)
        assert rt._callbacks is cb

    def test_on_step_progress_fired(self):
        """Verify _execute_plan fires on_step_progress when callbacks provided."""
        from brain.agent.agentic import _execute_plan
        from brain.tasks.model import Plan, PlanStep

        events: list[dict] = []

        class RecordingCallbacks(NullCallbacks):
            def on_step_progress(self, step_id, description, status, wave):
                events.append({"step_id": step_id, "status": status})

        plan = Plan(
            plan_id="p1",
            goal="test",
            steps=[
                PlanStep(step_id="s1", description="step one", tool_id=None),
                PlanStep(step_id="s2", description="step two", tool_id=None),
            ],
        )
        from brain.kernel.run_context import RunContext

        ctx = RunContext.create(agent_name="test", intent="test")
        artifacts, _ = _execute_plan(
            plan,
            ctx,
            registry=None,
            dry_run=True,
            extra_steps=None,
            callbacks=RecordingCallbacks(),
        )
        step_ids = [e["step_id"] for e in events]
        assert "s1" in step_ids
        assert "s2" in step_ids
        # Dry-run means completed status
        statuses = {e["step_id"]: e["status"] for e in events}
        assert statuses.get("s1") == "completed"


class TestAnthropicProviderStructuredOutput:
    def test_tool_choice_tool_name_payload(self):
        """Provider should send tool_choice = {type: tool, name: X} for 'tool:X'."""
        from brain.providers.anthropic_messages import AnthropicMessagesProvider

        provider = AnthropicMessagesProvider(model="claude-3-haiku-20240307")
        provider.api_key = "sk-test"

        captured: dict = {}

        def fake_urlopen(request, timeout=60):
            body = json.loads(request.data.decode())
            captured.update(body)
            response_body = json.dumps(
                {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tc1",
                            "name": "__structured_output__",
                            "input": {"x": 1},
                        }
                    ],
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                    },
                }
            ).encode()

            class FakeResp:
                def read(self):
                    return response_body

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    pass

            return FakeResp()

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = provider.generate(
                messages=[{"role": "user", "content": "go"}],
                tools=[],
                response_schema={
                    "type": "object",
                    "properties": {"x": {"type": "integer"}},
                    "required": ["x"],
                },
            )

        assert captured.get("tool_choice") == {"type": "tool", "name": "__structured_output__"}
        assert len(captured["tools"]) == 1
        assert captured["tools"][0]["name"] == "__structured_output__"
        assert result.tool_calls[0].name == "__structured_output__"
        assert result.tool_calls[0].arguments == {"x": 1}
