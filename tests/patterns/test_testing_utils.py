"""Tests for brain.patterns.testing — MockProvider, RecordingProvider, AgentHarness."""

from __future__ import annotations

import pytest

from brain.patterns.testing import (
    AgentHarness,
    MockProvider,
    RecordingProvider,
    assert_answer_contains,
    assert_iterations,
    assert_ok,
    assert_steps_taken,
    assert_tool_called,
    capture_events,
)
from brain.patterns.base import PatternResult, Step


# ---------------------------------------------------------------------------
# MockProvider
# ---------------------------------------------------------------------------


class TestMockProvider:
    def _msgs(self, text="hello"):
        return [{"role": "user", "content": text}]

    def test_returns_first_response(self):
        p = MockProvider(responses=["Response A", "Response B"])
        result = p.generate(self._msgs(), [])
        assert result.text == "Response A"

    def test_cycles_through_responses(self):
        p = MockProvider(responses=["A", "B", "C"])
        texts = [p.generate(self._msgs(), []).text for _ in range(3)]
        assert texts == ["A", "B", "C"]

    def test_repeats_last_by_default(self):
        p = MockProvider(responses=["A", "B"])
        texts = [p.generate(self._msgs(), []).text for _ in range(4)]
        assert texts == ["A", "B", "B", "B"]

    def test_cycle_mode_wraps_around(self):
        p = MockProvider(responses=["A", "B"], cycle=True)
        texts = [p.generate(self._msgs(), []).text for _ in range(6)]
        assert texts == ["A", "B", "A", "B", "A", "B"]

    def test_default_response_when_empty(self):
        p = MockProvider(responses=[])
        # Should use the built-in default
        result = p.generate(self._msgs(), [])
        assert result.text  # not empty

    def test_call_count_increments(self):
        p = MockProvider(responses=["A"])
        assert p.call_count == 0
        p.generate(self._msgs(), [])
        assert p.call_count == 1
        p.generate(self._msgs(), [])
        assert p.call_count == 2

    def test_call_log_records_messages(self):
        p = MockProvider(responses=["X"])
        msgs = [{"role": "user", "content": "test"}]
        p.generate(msgs, [])
        assert len(p.call_log) == 1
        assert p.call_log[0]["messages"] == msgs

    def test_reset_clears_count_and_log(self):
        p = MockProvider(responses=["A"])
        p.generate(self._msgs(), [])
        p.generate(self._msgs(), [])
        p.reset()
        assert p.call_count == 0
        assert p.call_log == []

    def test_add_response(self):
        p = MockProvider(responses=["A"])
        p.add_response("B")
        r1 = p.generate(self._msgs(), []).text
        r2 = p.generate(self._msgs(), []).text
        assert r1 == "A"
        assert r2 == "B"

    def test_name_property(self):
        p = MockProvider(model_name="my_model")
        assert "my_model" in p.name

    def test_generate_stream_yields_text_then_done(self):
        p = MockProvider(responses=["Hello world"])
        events = list(p.generate_stream([{"role": "user", "content": "hi"}], []))
        types = [e.type for e in events]
        assert "text_delta" in types
        assert events[-1].type == "done"
        text_event = next(e for e in events if e.type == "text_delta")
        assert text_event.text == "Hello world"

    def test_with_real_react_agent(self):
        from brain.patterns import ReActAgent

        p = MockProvider(responses=["Final Answer: Paris is the capital of France."])
        agent = ReActAgent(tools={}, provider=p, max_steps=3)
        result = agent.run("What is the capital of France?")
        assert result.ok
        assert p.call_count >= 1


# ---------------------------------------------------------------------------
# RecordingProvider
# ---------------------------------------------------------------------------


class TestRecordingProvider:
    def _msgs(self):
        return [{"role": "user", "content": "hello"}]

    def test_delegates_to_inner_provider(self):
        inner = MockProvider(responses=["inner response"])
        rec = RecordingProvider(inner)
        result = rec.generate(self._msgs(), [])
        assert result.text == "inner response"

    def test_records_each_call(self):
        inner = MockProvider(responses=["A", "B"])
        rec = RecordingProvider(inner)
        rec.generate(self._msgs(), [])
        rec.generate(self._msgs(), [])
        assert len(rec.records) == 2
        assert rec.records[0].result_text == "A"
        assert rec.records[1].result_text == "B"

    def test_call_index_increments(self):
        inner = MockProvider(responses=["A", "B", "C"])
        rec = RecordingProvider(inner)
        for _ in range(3):
            rec.generate(self._msgs(), [])
        indices = [r.call_index for r in rec.records]
        assert indices == [0, 1, 2]

    def test_total_tokens_sum(self):
        class FakeProvider(MockProvider):
            def generate(self, messages, tools, **kw):
                r = super().generate(messages, tools, **kw)
                r.input_tokens = 10
                r.output_tokens = 20
                return r

        inner = FakeProvider(responses=["A", "B"])
        rec = RecordingProvider(inner)
        rec.generate(self._msgs(), [])
        rec.generate(self._msgs(), [])
        assert rec.total_input_tokens == 20
        assert rec.total_output_tokens == 40

    def test_clear_resets_records(self):
        inner = MockProvider(responses=["A"])
        rec = RecordingProvider(inner)
        rec.generate(self._msgs(), [])
        rec.clear()
        assert rec.records == []

    def test_name_includes_inner_name(self):
        inner = MockProvider(model_name="test")
        rec = RecordingProvider(inner)
        assert "mock:test" in rec.name


# ---------------------------------------------------------------------------
# Assertion helpers
# ---------------------------------------------------------------------------


def _result(answer="", ok=True, iterations=1, steps=None, error=None):
    return PatternResult(
        answer=answer,
        ok=ok,
        iterations=iterations,
        steps=steps or [],
        error=error,
    )


class TestAssertOk:
    def test_passes_when_ok(self):
        assert_ok(_result(ok=True))  # no exception

    def test_fails_when_not_ok(self):
        with pytest.raises(AssertionError, match="failed"):
            assert_ok(_result(ok=False, error="timeout"))


class TestAssertAnswerContains:
    def test_passes_when_all_keywords_present(self):
        assert_answer_contains(_result(answer="Paris is the capital of France"), "paris", "france")

    def test_case_insensitive(self):
        assert_answer_contains(_result(answer="OAUTH2 is used"), "oauth2")

    def test_fails_when_keyword_missing(self):
        with pytest.raises(AssertionError, match="missing"):
            assert_answer_contains(_result(answer="Hello world"), "oauth2")

    def test_reports_all_missing(self):
        with pytest.raises(AssertionError) as exc_info:
            assert_answer_contains(_result(answer="x"), "foo", "bar")
        assert "foo" in str(exc_info.value)
        assert "bar" in str(exc_info.value)

    def test_empty_answer(self):
        with pytest.raises(AssertionError):
            assert_answer_contains(_result(answer=""), "something")


class TestAssertToolCalled:
    def test_passes_when_tool_present_in_steps(self):
        steps = [Step(index=0, action="search", action_input="RAG")]
        assert_tool_called(_result(steps=steps), "search")

    def test_fails_when_tool_absent(self):
        with pytest.raises(AssertionError, match="never called"):
            assert_tool_called(_result(steps=[]), "search")

    def test_fails_with_list_of_used_tools(self):
        steps = [Step(index=0, action="fetch")]
        with pytest.raises(AssertionError, match="fetch"):
            assert_tool_called(_result(steps=steps), "search")


class TestAssertStepsTaken:
    def test_passes_within_range(self):
        steps = [Step(index=i) for i in range(3)]
        assert_steps_taken(_result(steps=steps), min_steps=1, max_steps=5)

    def test_fails_below_min(self):
        with pytest.raises(AssertionError, match="≥2"):
            assert_steps_taken(_result(steps=[Step(index=0)]), min_steps=2)

    def test_fails_above_max(self):
        steps = [Step(index=i) for i in range(5)]
        with pytest.raises(AssertionError, match="≤3"):
            assert_steps_taken(_result(steps=steps), max_steps=3)

    def test_no_max(self):
        steps = [Step(index=i) for i in range(10)]
        assert_steps_taken(_result(steps=steps), min_steps=1)  # no exception


class TestAssertIterations:
    def test_passes_within_range(self):
        assert_iterations(_result(iterations=3), min_iters=2, max_iters=5)

    def test_fails_below_min(self):
        with pytest.raises(AssertionError, match="≥3"):
            assert_iterations(_result(iterations=1), min_iters=3)

    def test_fails_above_max(self):
        with pytest.raises(AssertionError, match="≤2"):
            assert_iterations(_result(iterations=5), max_iters=2)


# ---------------------------------------------------------------------------
# capture_events
# ---------------------------------------------------------------------------


class TestCaptureEvents:
    def test_collects_all_events(self):
        from brain.patterns import StreamingReActAgent

        p = MockProvider(responses=["Final Answer: The result."])
        agent = StreamingReActAgent(tools={}, provider=p, max_steps=3)
        events = capture_events(agent, "Test question")
        assert len(events) > 0

    def test_final_event_present(self):
        from brain.patterns import StreamingReActAgent, EventKind

        p = MockProvider(responses=["Final Answer: Done."])
        agent = StreamingReActAgent(tools={}, provider=p, max_steps=3)
        events = capture_events(agent, "Question?")
        kinds = [e.kind for e in events]
        assert EventKind.FINAL in kinds


# ---------------------------------------------------------------------------
# AgentHarness
# ---------------------------------------------------------------------------


class TestAgentHarness:
    def test_context_manager(self):
        with AgentHarness(responses=["Final Answer: hello"]) as h:
            assert h.provider is not None

    def test_react_factory(self):
        with AgentHarness(responses=["Final Answer: Paris"]) as h:
            result = h.react("Capital of France?")
            assert result.ok

    def test_rag_factory(self):
        with AgentHarness(responses=["Based on context, the answer is OAuth2."]) as h:
            result = h.rag(
                "What auth is used?",
                corpus=["The API uses OAuth2."],
            )
            assert result.ok

    def test_reflexion_factory(self):
        with AgentHarness(responses=["My answer.", "Refined answer."]) as h:
            result = h.reflexion("Explain RAG", max_iterations=2)
            assert result.ok

    def test_plan_factory(self):
        with AgentHarness(responses=["Step 1: research. Final Answer: Done."]) as h:
            result = h.plan("Plan a project")
            assert result.ok

    def test_last_result_property(self):
        with AgentHarness(responses=["Final Answer: A"]) as h:
            assert h.last_result is None
            result = h.react("Q")
            assert h.last_result is result

    def test_all_results_accumulates(self):
        with AgentHarness(responses=["Final Answer: A", "Final Answer: B"], cycle=True) as h:
            h.react("Q1")
            h.react("Q2")
            assert len(h.all_results) == 2

    def test_assert_ok_on_last(self):
        with AgentHarness(responses=["Final Answer: yes"]) as h:
            h.react("Is this ok?")
            h.assert_ok()  # uses last result

    def test_assert_answer_contains_with_result(self):
        with AgentHarness(responses=["Final Answer: retrieval augmented generation"]) as h:
            result = h.react("Explain RAG")
            h.assert_answer_contains(result, "retrieval")

    def test_assert_answer_contains_shorthand(self):
        with AgentHarness(responses=["Final Answer: oauth2 is the auth method"]) as h:
            h.react("What is the auth?")
            h.assert_answer_contains("oauth2")  # uses last result

    def test_assert_call_count(self):
        with AgentHarness(responses=["Final Answer: done"], cycle=True) as h:
            h.react("Q1")
            h.react("Q2")
            # Each react call makes ≥1 provider call
            assert h.provider.call_count >= 2

    def test_provider_shared_across_calls(self):
        with AgentHarness(responses=["Final Answer: ok"], cycle=True) as h:
            h.react("Q1")
            h.react("Q2")
            assert h.provider.call_count >= 2

    def test_no_result_assert_ok_raises(self):
        with AgentHarness() as h:
            with pytest.raises(AssertionError, match="No result"):
                h.assert_ok()

    def test_mock_provider_accessible_for_inspection(self):
        with AgentHarness(responses=["Final Answer: test"]) as h:
            h.react("Hello?")
            assert isinstance(h.provider, MockProvider)
            assert h.provider.call_count >= 1
            assert len(h.provider.call_log) >= 1


# ---------------------------------------------------------------------------
# Integration: MockProvider drives real patterns end-to-end
# ---------------------------------------------------------------------------


class TestMockProviderIntegration:
    def test_react_with_tool_call_response(self):
        from brain.patterns import ReActAgent

        responses = [
            "Thought: I need to search\nAction: search\nAction Input: RAG\n",
            "Thought: I have enough info\nFinal Answer: RAG is retrieval-augmented generation.",
        ]
        p = MockProvider(responses=responses)
        agent = ReActAgent(
            tools={"search": lambda q: f"[results for {q}]"},
            provider=p,
            max_steps=4,
        )
        result = agent.run("What is RAG?")
        assert result.ok

    def test_recording_wraps_mock(self):
        from brain.patterns import ReflexionAgent

        inner = MockProvider(responses=["Draft answer.", "Refined answer."])
        rec = RecordingProvider(inner)
        agent = ReflexionAgent(provider=rec, max_iterations=2)
        result = agent.run("Explain fine-tuning")
        assert result.ok
        assert len(rec.records) >= 1

    def test_harness_assert_tool_not_available_on_rag(self):
        """RAG steps don't have named tool actions — assert_tool_called should fail."""
        with AgentHarness(responses=["Based on the context: OAuth2."]) as h:
            result = h.rag("What auth?", corpus=["The API uses OAuth2."])
            with pytest.raises(AssertionError):
                h.assert_tool_called("search", result)
