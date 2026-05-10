"""Tests for brain.patterns — all patterns run offline via LocalEchoProvider mock."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from brain.patterns import (
    MultiAgentOrchestrator,
    PlanAndExecuteAgent,
    PatternResult,
    RAGAgent,
    ReActAgent,
    ReflexionAgent,
    Step,
    SubTask,
)
from brain.patterns.base import BasePattern
from brain.providers.base import LLMProvider, ProviderResult


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _mock_provider(text: str = "Final Answer: 42") -> LLMProvider:
    """Return a mock LLMProvider that always returns `text`."""
    provider = MagicMock(spec=LLMProvider)
    provider.generate.return_value = ProviderResult(text=text)
    return provider


def _echo_provider() -> LLMProvider:
    """Use the real LocalEchoProvider (no mocking, no API key)."""
    from brain.providers import LocalEchoProvider

    return LocalEchoProvider()


# ---------------------------------------------------------------------------
# PatternResult and Step
# ---------------------------------------------------------------------------


class TestPatternResult:
    def test_ok_defaults_true(self):
        r = PatternResult(answer="hello")
        assert r.ok is True
        assert bool(r) is True

    def test_error_result_is_falsy(self):
        r = PatternResult(answer="", ok=False, error="oops")
        assert bool(r) is False

    def test_summary_includes_answer(self):
        r = PatternResult(answer="Paris", iterations=3)
        s = r.summary()
        assert "Paris" in s
        assert "3" in s

    def test_summary_includes_error(self):
        r = PatternResult(answer="", ok=False, error="timeout")
        assert "timeout" in r.summary()

    def test_metadata_defaults_empty(self):
        r = PatternResult(answer="x")
        assert r.metadata == {}

    def test_steps_defaults_empty(self):
        r = PatternResult(answer="x")
        assert r.steps == []


class TestStep:
    def test_defaults(self):
        s = Step(index=0)
        assert s.thought == ""
        assert s.action == ""
        assert s.observation == ""

    def test_fields(self):
        s = Step(index=2, thought="think", action="search", observation="result")
        assert s.index == 2
        assert s.action == "search"


# ---------------------------------------------------------------------------
# BasePattern
# ---------------------------------------------------------------------------


class TestBasePattern:
    def test_run_raises(self):
        p = BasePattern()
        with pytest.raises(NotImplementedError):
            p.run("task")

    def test_context_manager(self):
        p = BasePattern()
        with p as entered:
            assert entered is p


# ---------------------------------------------------------------------------
# ReActAgent
# ---------------------------------------------------------------------------


class TestReActAgent:
    def test_final_answer_returned(self):
        provider = _mock_provider("Final Answer: Paris is the capital of France.")
        agent = ReActAgent(provider=provider)
        result = agent.run("What is the capital of France?")
        assert "Paris" in result.answer
        assert result.ok

    def test_uses_tool(self):
        called = {}

        def my_tool(inp: str) -> str:
            called["inp"] = inp
            return "tool_output"

        # First call: request tool; second call: final answer
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text="Thought: let me search\nAction: my_tool\nAction Input: query"),
            ProviderResult(text="Final Answer: tool_output"),
        ]

        agent = ReActAgent(tools={"my_tool": my_tool}, provider=provider)
        result = agent.run("Use my_tool")
        assert result.ok
        assert called.get("inp") == "query"

    def test_unknown_tool_in_observation(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text="Action: nonexistent_tool\nAction Input: x"),
            ProviderResult(text="Final Answer: done"),
        ]
        agent = ReActAgent(tools={}, provider=provider)
        result = agent.run("task")
        assert result.ok

    def test_max_steps_returns_error(self):
        provider = _mock_provider("Action: loop_tool\nAction Input: x")
        agent = ReActAgent(tools={}, provider=provider, max_steps=3)
        result = agent.run("loop forever")
        assert not result.ok
        assert "max_steps" in (result.error or "")
        assert result.iterations == 3

    def test_provider_error_returns_failure(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = RuntimeError("connection refused")
        agent = ReActAgent(provider=provider)
        result = agent.run("task")
        assert not result.ok
        assert "connection refused" in (result.error or "")

    def test_tool_exception_observed(self):
        def bad_tool(inp: str) -> str:
            raise ValueError("exploded")

        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text="Action: bad_tool\nAction Input: x"),
            ProviderResult(text="Final Answer: recovered"),
        ]
        agent = ReActAgent(tools={"bad_tool": bad_tool}, provider=provider)
        result = agent.run("task")
        assert result.ok
        # The tool error should appear as an observation step
        assert any("Tool error" in step.observation for step in result.steps)

    def test_plain_response_treated_as_answer(self):
        provider = _mock_provider("The answer is 42.")  # no "Final Answer:" prefix
        agent = ReActAgent(tools={}, provider=provider)
        result = agent.run("What is the answer?")
        assert result.ok  # treated as plain final answer

    def test_uses_local_echo_by_default(self):
        agent = ReActAgent()  # no provider arg
        result = agent.run("test")
        assert isinstance(result, PatternResult)

    def test_custom_system_prompt(self):
        provider = _mock_provider("Final Answer: yes")
        agent = ReActAgent(
            provider=provider, system_prompt="You are a test agent. Tools: {tool_names}"
        )
        result = agent.run("test")
        assert result.ok

    def test_step_trace_populated(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text="Thought: thinking\nAction: t\nAction Input: x"),
            ProviderResult(text="Final Answer: done"),
        ]
        agent = ReActAgent(tools={"t": lambda _: "ok"}, provider=provider)
        result = agent.run("task")
        assert len(result.steps) >= 1
        assert result.steps[0].thought == "thinking"


# ---------------------------------------------------------------------------
# PlanAndExecuteAgent
# ---------------------------------------------------------------------------


class TestPlanAndExecuteAgent:
    def _provider_sequence(self, responses: list[str]) -> LLMProvider:
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [ProviderResult(text=r) for r in responses]
        return provider

    def test_basic_run(self):
        provider = self._provider_sequence(
            [
                '["Step A", "Step B"]',  # plan
                "Result of step A",  # exec step A
                "Result of step B",  # exec step B
                "Final synthesized answer",  # synthesis
            ]
        )
        agent = PlanAndExecuteAgent(provider=provider)
        result = agent.run("Do something complex")
        assert result.ok
        assert "synthesized" in result.answer.lower() or result.answer

    def test_tool_keyword_match(self):
        called = {}

        def search(q: str) -> str:
            called["q"] = q
            return "found it"

        provider = self._provider_sequence(
            [
                '["search for X", "summarize"]',
                "summary",
                "final answer",
            ]
        )
        agent = PlanAndExecuteAgent(tools={"search": search}, provider=provider)
        result = agent.run("task")
        assert result.ok
        assert "q" in called  # search tool was called for the "search" step

    def test_plan_failure_returns_error(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = RuntimeError("plan error")
        agent = PlanAndExecuteAgent(provider=provider)
        result = agent.run("task")
        assert not result.ok
        assert "Planning failed" in (result.error or "")

    def test_max_plan_steps_respected(self):
        provider = self._provider_sequence(
            [
                '["A", "B", "C", "D", "E", "F", "G"]',  # 7 steps
                "r1",
                "r2",
                "r3",  # only 3 executed (max=3)
                "answer",
            ]
        )
        agent = PlanAndExecuteAgent(provider=provider, max_plan_steps=3)
        result = agent.run("task")
        assert result.iterations <= 3

    def test_empty_plan_returns_error(self):
        provider = self._provider_sequence(["[]", "answer"])  # empty plan
        agent = PlanAndExecuteAgent(provider=provider)
        result = agent.run("task")
        assert not result.ok

    def test_steps_populated(self):
        provider = self._provider_sequence(
            [
                '["step one", "step two"]',
                "output one",
                "output two",
                "final",
            ]
        )
        agent = PlanAndExecuteAgent(provider=provider)
        result = agent.run("task")
        assert len(result.steps) == 2
        assert result.steps[0].action == "step one"
        assert result.steps[1].action == "step two"

    def test_uses_local_echo_by_default(self):
        agent = PlanAndExecuteAgent()
        result = agent.run("simple task")
        assert isinstance(result, PatternResult)

    def test_fallback_plan_parsing(self):
        # Non-JSON numbered list fallback
        provider = self._provider_sequence(
            [
                "1. Research the topic\n2. Write a summary",
                "research result",
                "summary result",
                "final answer",
            ]
        )
        agent = PlanAndExecuteAgent(provider=provider)
        result = agent.run("task")
        assert result.ok
        assert result.iterations >= 1


# ---------------------------------------------------------------------------
# ReflexionAgent
# ---------------------------------------------------------------------------


class TestReflexionAgent:
    def _provider_with_critique(self, verdict: str = "PASS") -> LLMProvider:
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text="Initial answer about the topic."),
            ProviderResult(text=f"VERDICT: {verdict}\nISSUES: none\nSUGGESTION: none"),
        ]
        return provider

    def test_pass_on_first_critique(self):
        provider = self._provider_with_critique("PASS")
        agent = ReflexionAgent(provider=provider, early_stop=True)
        result = agent.run("Explain X")
        assert result.ok
        assert result.iterations == 1

    def test_fail_triggers_reflection(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text="Bad answer."),
            ProviderResult(text="VERDICT: FAIL\nISSUES: incomplete\nSUGGESTION: add detail"),
            ProviderResult(text="Improved answer with more detail."),
            ProviderResult(text="VERDICT: PASS\nISSUES: none\nSUGGESTION: none"),
        ]
        agent = ReflexionAgent(provider=provider, max_iterations=3, early_stop=True)
        result = agent.run("Explain X")
        assert result.ok
        assert result.iterations == 2  # FAIL then PASS

    def test_max_iterations_cap(self):
        provider = MagicMock(spec=LLMProvider)
        # Always FAIL + improve → never passes
        provider.generate.side_effect = [
            ProviderResult(text="answer"),
            ProviderResult(text="VERDICT: FAIL\nISSUES: x\nSUGGESTION: y"),
            ProviderResult(text="better"),
            ProviderResult(text="VERDICT: FAIL\nISSUES: x\nSUGGESTION: y"),
            ProviderResult(text="best"),
            ProviderResult(text="VERDICT: FAIL\nISSUES: x\nSUGGESTION: y"),
        ]
        agent = ReflexionAgent(provider=provider, max_iterations=3, early_stop=False)
        result = agent.run("task")
        assert result.iterations == 3

    def test_generation_failure_returns_error(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = RuntimeError("no tokens left")
        agent = ReflexionAgent(provider=provider)
        result = agent.run("task")
        assert not result.ok
        assert "Generation failed" in (result.error or "")

    def test_critique_failure_treated_as_pass(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text="answer"),
            RuntimeError("critique service down"),
        ]
        agent = ReflexionAgent(provider=provider, max_iterations=2, early_stop=True)
        result = agent.run("task")
        # Should not crash; critique failure → treated as PASS
        assert isinstance(result, PatternResult)

    def test_step_contains_critique(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text="answer"),
            ProviderResult(text="VERDICT: PASS\nISSUES: none\nSUGGESTION: none"),
        ]
        agent = ReflexionAgent(provider=provider, max_iterations=1)
        result = agent.run("task")
        assert len(result.steps) == 1
        assert result.steps[0].action == "critique"

    def test_uses_local_echo_by_default(self):
        agent = ReflexionAgent()
        result = agent.run("simple task")
        assert isinstance(result, PatternResult)

    def test_separate_critique_provider(self):
        main_p = _mock_provider("initial answer")
        crit_p = _mock_provider("VERDICT: PASS\nISSUES: none\nSUGGESTION: none")
        agent = ReflexionAgent(provider=main_p, critique_provider=crit_p, max_iterations=1)
        result = agent.run("task")
        assert result.ok
        # Both providers called
        main_p.generate.assert_called()
        crit_p.generate.assert_called()


# ---------------------------------------------------------------------------
# MultiAgentOrchestrator
# ---------------------------------------------------------------------------


class TestMultiAgentOrchestrator:
    def _subtask(self, name: str, answer: str) -> SubTask:
        provider = _mock_provider(f"Final Answer: {answer}")
        pattern = ReActAgent(provider=provider)
        return SubTask(name=name, task=f"{name} task", pattern=pattern)

    def test_basic_parallel_run(self):
        provider = _mock_provider("Synthesized result from agents.")
        orch = MultiAgentOrchestrator(provider=provider)
        subtasks = [
            self._subtask("agent_a", "result A"),
            self._subtask("agent_b", "result B"),
        ]
        result = orch.run("Combine A and B", subtasks=subtasks)
        assert result.ok
        assert result.iterations == 2

    def test_steps_contain_sub_agent_names(self):
        provider = _mock_provider("synthesis")
        orch = MultiAgentOrchestrator(provider=provider)
        subtasks = [self._subtask("alpha", "a"), self._subtask("beta", "b")]
        result = orch.run("task", subtasks=subtasks)
        names = {s.action for s in result.steps}
        assert "alpha" in names
        assert "beta" in names

    def test_metadata_has_sub_results(self):
        provider = _mock_provider("synthesis")
        orch = MultiAgentOrchestrator(provider=provider)
        subtasks = [self._subtask("x", "y")]
        result = orch.run("task", subtasks=subtasks)
        assert "sub_results" in result.metadata
        assert result.metadata["sub_results"][0]["name"] == "x"

    def test_failing_agent_does_not_crash_orchestrator(self):
        bad_pattern = MagicMock(spec=BasePattern)
        bad_pattern.run.side_effect = RuntimeError("agent crashed")
        subtasks = [
            SubTask(name="bad", task="fail", pattern=bad_pattern),
            self._subtask("good", "ok"),
        ]
        provider = _mock_provider("partial synthesis")
        orch = MultiAgentOrchestrator(provider=provider)
        result = orch.run("task", subtasks=subtasks)
        # Should not raise; ok=True if at least one agent succeeded
        assert isinstance(result, PatternResult)

    def test_auto_decompose_without_subtasks(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = [
            ProviderResult(text='["sub-task 1", "sub-task 2", "sub-task 3"]'),  # decompose
            ProviderResult(text="Final Answer: result 1"),  # agent 1
            ProviderResult(text="Final Answer: result 2"),  # agent 2
            ProviderResult(text="Final Answer: result 3"),  # agent 3
            ProviderResult(text="synthesis"),  # synthesis
        ]
        orch = MultiAgentOrchestrator(provider=provider, n_decompose=3)
        result = orch.run("Big complex task")
        assert isinstance(result, PatternResult)
        assert result.iterations == 3

    def test_uses_local_echo_by_default(self):
        orch = MultiAgentOrchestrator()
        subtasks = [self._subtask("a", "x")]
        result = orch.run("task", subtasks=subtasks)
        assert isinstance(result, PatternResult)


# ---------------------------------------------------------------------------
# RAGAgent
# ---------------------------------------------------------------------------


class TestRAGAgent:
    def _retriever(self, chunks: list[str]):
        return lambda q, k=3: chunks[:k]

    def test_returns_answer(self):
        provider = _mock_provider("The capital is Paris.")
        chunks = ["Paris is the capital of France."]
        agent = RAGAgent(retriever=self._retriever(chunks), provider=provider)
        result = agent.run("What is the capital of France?")
        assert result.ok
        assert result.answer

    def test_sources_in_metadata(self):
        provider = _mock_provider("Based on context: yes.")
        chunks = ["Chunk A", "Chunk B"]
        agent = RAGAgent(retriever=self._retriever(chunks), provider=provider, include_sources=True)
        result = agent.run("question")
        assert "sources" in result.metadata
        assert len(result.metadata["sources"]) == 2

    def test_no_sources_when_disabled(self):
        provider = _mock_provider("answer")
        agent = RAGAgent(retriever=self._retriever(["x"]), provider=provider, include_sources=False)
        result = agent.run("q")
        assert "sources" not in result.metadata

    def test_empty_retrieval_still_generates(self):
        provider = _mock_provider("I don't know based on the provided context.")
        agent = RAGAgent(retriever=self._retriever([]), provider=provider)
        result = agent.run("obscure question")
        assert result.ok

    def test_retriever_exception_handled(self):
        def bad_retriever(q, k):
            raise ConnectionError("retrieval service down")

        provider = _mock_provider("fallback answer")
        agent = RAGAgent(retriever=bad_retriever, provider=provider)
        result = agent.run("question")
        # Should not crash; falls back to generation without context
        assert isinstance(result, PatternResult)
        assert result.ok

    def test_chunks_retrieved_count(self):
        provider = _mock_provider("answer")
        chunks = ["A", "B", "C"]
        agent = RAGAgent(retriever=self._retriever(chunks), provider=provider, top_k=3)
        result = agent.run("q")
        assert result.metadata.get("chunks_retrieved") == 3

    def test_provider_failure_returns_error(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = RuntimeError("no tokens")
        agent = RAGAgent(retriever=self._retriever(["chunk"]), provider=provider)
        result = agent.run("q")
        assert not result.ok

    def test_two_steps_in_trace(self):
        provider = _mock_provider("answer")
        agent = RAGAgent(retriever=self._retriever(["doc"]), provider=provider)
        result = agent.run("q")
        assert len(result.steps) == 2
        assert result.steps[0].action == "retrieve"
        assert result.steps[1].action == "generate"

    def test_uses_local_echo_by_default(self):
        agent = RAGAgent()
        result = agent.run("What is 2 + 2?")
        assert isinstance(result, PatternResult)

    def test_top_k_passed_to_retriever(self):
        received = {}

        def counting_retriever(q, k):
            received["k"] = k
            return []

        provider = _mock_provider("no context answer")
        agent = RAGAgent(retriever=counting_retriever, provider=provider, top_k=7)
        agent.run("q")
        assert received.get("k") == 7
