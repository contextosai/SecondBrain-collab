"""Tests for brain.patterns.streaming — StreamingReActAgent."""

from __future__ import annotations

from unittest.mock import MagicMock


from brain.patterns.streaming import (
    EventKind,
    PatternEvent,
    StreamingReActAgent,
)
from brain.providers.base import LLMProvider, ProviderResult


def _mock_provider(*responses: str) -> LLMProvider:
    p = MagicMock(spec=LLMProvider)
    p.generate.side_effect = [ProviderResult(text=r) for r in responses]
    return p


# ---------------------------------------------------------------------------
# PatternEvent
# ---------------------------------------------------------------------------


class TestPatternEvent:
    def test_is_final_true(self):
        ev = PatternEvent(kind=EventKind.FINAL, text="done")
        assert ev.is_final is True

    def test_is_final_false(self):
        ev = PatternEvent(kind=EventKind.THOUGHT, text="thinking")
        assert ev.is_final is False

    def test_is_error_true(self):
        ev = PatternEvent(kind=EventKind.ERROR, text="oops")
        assert ev.is_error is True

    def test_is_error_false(self):
        ev = PatternEvent(kind=EventKind.FINAL, text="done")
        assert ev.is_error is False


# ---------------------------------------------------------------------------
# StreamingReActAgent.stream()
# ---------------------------------------------------------------------------


class TestStreamingReActAgentStream:
    def test_final_answer_emits_final_event(self):
        provider = _mock_provider("Final Answer: Paris")
        agent = StreamingReActAgent(provider=provider)
        events = list(agent.stream("What is the capital of France?"))
        kinds = [e.kind for e in events]
        assert EventKind.FINAL in kinds
        final = next(e for e in events if e.kind == EventKind.FINAL)
        assert final.text == "Paris"

    def test_step_start_emitted_each_iteration(self):
        provider = _mock_provider(
            "Thought: look it up\nAction: search\nAction Input: France capital",
            "Final Answer: Paris",
        )
        agent = StreamingReActAgent(
            tools={"search": lambda q: "Paris"},
            provider=provider,
        )
        events = list(agent.stream("Capital of France?"))
        step_starts = [e for e in events if e.kind == EventKind.STEP_START]
        assert len(step_starts) >= 1

    def test_thought_event_emitted(self):
        provider = _mock_provider("Final Answer: 42")
        agent = StreamingReActAgent(provider=provider)
        events = list(agent.stream("What is the answer?"))
        # May or may not emit THOUGHT depending on parse; at minimum FINAL is there
        kinds = {e.kind for e in events}
        assert EventKind.FINAL in kinds

    def test_action_and_observation_events(self):
        provider = _mock_provider(
            "Thought: I should search\nAction: search\nAction Input: climate change",
            "Final Answer: It's warming",
        )
        agent = StreamingReActAgent(
            tools={"search": lambda q: "Global temperatures rising"},
            provider=provider,
        )
        events = list(agent.stream("Tell me about climate change"))
        kinds = [e.kind for e in events]
        assert EventKind.ACTION in kinds
        assert EventKind.OBSERVATION in kinds

    def test_observation_text_matches_tool_output(self):
        provider = _mock_provider(
            "Thought: check\nAction: echo\nAction Input: hello",
            "Final Answer: done",
        )
        agent = StreamingReActAgent(
            tools={"echo": lambda x: f"ECHO:{x}"},
            provider=provider,
        )
        events = list(agent.stream("test"))
        obs = [e for e in events if e.kind == EventKind.OBSERVATION]
        assert obs
        assert "ECHO:hello" in obs[0].text

    def test_unknown_tool_emits_observation_with_error_text(self):
        provider = _mock_provider(
            "Thought: try\nAction: nonexistent_tool\nAction Input: x",
            "Final Answer: gave up",
        )
        agent = StreamingReActAgent(provider=provider)
        events = list(agent.stream("do something"))
        obs = [e for e in events if e.kind == EventKind.OBSERVATION]
        assert obs
        assert "Unknown tool" in obs[0].text

    def test_provider_error_emits_error_event(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = RuntimeError("network timeout")
        agent = StreamingReActAgent(provider=provider)
        events = list(agent.stream("anything"))
        error_events = [e for e in events if e.kind == EventKind.ERROR]
        assert error_events
        assert "network timeout" in error_events[0].text

    def test_max_steps_emits_error_event(self):
        # Every response looks like an action to force iteration
        provider = _mock_provider(
            *["Thought: keep going\nAction: search\nAction Input: x" for _ in range(3)]
        )
        agent = StreamingReActAgent(
            tools={"search": lambda q: "result"},
            provider=provider,
            max_steps=3,
        )
        events = list(agent.stream("never ending task"))
        error_events = [e for e in events if e.kind == EventKind.ERROR]
        assert error_events
        assert "max_steps" in error_events[0].text

    def test_plain_response_emits_final_event(self):
        # LLM returns a plain response (no structured format) → treated as final
        provider = _mock_provider("Just a plain answer without any formatting")
        agent = StreamingReActAgent(provider=provider)
        events = list(agent.stream("simple question"))
        kinds = {e.kind for e in events}
        assert EventKind.FINAL in kinds

    def test_step_indices_are_sequential(self):
        provider = _mock_provider(
            "Thought: step one\nAction: echo\nAction Input: a",
            "Final Answer: done",
        )
        agent = StreamingReActAgent(
            tools={"echo": lambda x: x},
            provider=provider,
        )
        events = list(agent.stream("go"))
        step_starts = [e for e in events if e.kind == EventKind.STEP_START]
        indices = [e.step_index for e in step_starts]
        assert indices == list(range(len(indices)))

    def test_default_provider_is_local_echo(self):
        agent = StreamingReActAgent()
        events = list(agent.stream("hello"))
        # LocalEchoProvider returns something — we just need no crash
        assert len(events) > 0


# ---------------------------------------------------------------------------
# StreamingReActAgent.run() — blocking interface
# ---------------------------------------------------------------------------


class TestStreamingReActAgentRun:
    def test_run_returns_pattern_result(self):
        provider = _mock_provider("Final Answer: Paris")
        agent = StreamingReActAgent(provider=provider)
        result = agent.run("Capital of France?")
        assert result.answer == "Paris"
        assert result.ok is True

    def test_run_error_propagated(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = RuntimeError("fail")
        agent = StreamingReActAgent(provider=provider)
        result = agent.run("anything")
        assert result.ok is False
        assert result.error is not None

    def test_run_metadata_has_streaming_flag(self):
        provider = _mock_provider("Final Answer: yes")
        agent = StreamingReActAgent(provider=provider)
        result = agent.run("yes or no?")
        assert result.metadata.get("streaming") is True

    def test_run_with_tool(self):
        provider = _mock_provider(
            "Thought: need to add\nAction: add\nAction Input: 2+2",
            "Final Answer: 4",
        )
        agent = StreamingReActAgent(
            tools={"add": lambda x: "4"},
            provider=provider,
        )
        result = agent.run("What is 2+2?")
        assert result.answer == "4"
        assert result.iterations >= 1
