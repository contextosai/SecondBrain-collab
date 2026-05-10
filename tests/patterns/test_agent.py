"""Tests for brain.patterns.agent — unified Agent smart dispatcher."""

from __future__ import annotations

from brain.patterns import Agent
from brain.patterns.testing import MockProvider


# ---------------------------------------------------------------------------
# Pattern auto-selection
# ---------------------------------------------------------------------------


class TestPatternSelection:
    def _agent(self, **kwargs) -> Agent:
        return Agent(provider=MockProvider(responses=["Final Answer: ok."], cycle=True), **kwargs)

    def test_default_selects_react(self):
        a = self._agent()
        a.run("What is RAG?")
        assert a.last_pattern_used == "react"

    def test_tools_selects_react(self):
        a = self._agent(tools={"search": lambda q: q})
        a.run("Something generic")
        assert a.last_pattern_used == "react"

    def test_retriever_selects_rag(self):
        a = self._agent(retriever=lambda q, k=3: ["doc"])
        a.run("Something generic")
        assert a.last_pattern_used == "rag"

    def test_rag_keywords_selects_rag(self):
        a = self._agent()
        a.run("According to our docs, what is the rate limit?")
        assert a.last_pattern_used == "rag"

    def test_reflexion_keywords_selects_reflexion(self):
        a = self._agent()
        a.run("Review and critique this Python code for correctness")
        assert a.last_pattern_used == "reflexion"

    def test_plan_keywords_selects_plan(self):
        a = self._agent()
        a.run("Research and outline the history of transformers step by step")
        assert a.last_pattern_used == "plan"

    def test_tools_plus_plan_keywords_selects_plan(self):
        a = self._agent(tools={"search": lambda q: q})
        a.run("Research the history of machine learning")
        assert a.last_pattern_used == "plan"

    def test_explicit_pattern_overrides_auto(self):
        a = self._agent(pattern="reflexion")
        a.run("What is RAG?")
        assert a.last_pattern_used == "reflexion"

    def test_explicit_rag_overrides_tools(self):
        a = self._agent(pattern="rag", retriever=lambda q, k=3: ["d"])
        a.run("Search for something")
        assert a.last_pattern_used == "rag"

    def test_explicit_hitl(self):
        a = self._agent(pattern="hitl")
        a.run("Delete old records")
        assert a.last_pattern_used == "hitl"

    def test_explicit_multi(self):
        a = self._agent(pattern="multi")
        a.run("Parallel task")
        assert a.last_pattern_used == "multi"


# ---------------------------------------------------------------------------
# run() interface
# ---------------------------------------------------------------------------


class TestAgentRun:
    def _provider(self):
        return MockProvider(responses=["Final Answer: Test answer."], cycle=True)

    def test_run_returns_pattern_result(self):
        from brain.patterns.base import PatternResult

        a = Agent(provider=self._provider())
        result = a.run("Hello?")
        assert isinstance(result, PatternResult)

    def test_run_ok(self):
        a = Agent(provider=self._provider())
        result = a.run("What is 2+2?")
        assert result.ok

    def test_run_with_tools(self):
        p = self._provider()
        a = Agent(tools={"echo": lambda x: x}, provider=p)
        result = a.run("Echo hello")
        assert result.ok

    def test_run_with_retriever(self):
        p = self._provider()
        a = Agent(retriever=lambda q, k=3: ["OAuth2 is used."], provider=p)
        result = a.run("What auth?")
        assert result.ok

    def test_run_reflexion(self):
        p = MockProvider(responses=["Draft.", "Refined."], cycle=True)
        a = Agent(pattern="reflexion", provider=p, max_iterations=2)
        result = a.run("Explain RAG")
        assert result.ok

    def test_run_plan(self):
        p = self._provider()
        a = Agent(pattern="plan", provider=p, max_plan_steps=3)
        result = a.run("Plan a deployment")
        assert result.ok

    def test_run_chain(self):
        p = self._provider()
        a = Agent(
            chain=["rag", "reflexion"],
            retriever=lambda q, k=3: ["Doc 1", "Doc 2"],
            provider=p,
        )
        result = a.run("What is secure auth?")
        assert result.ok
        assert a.last_pattern_used == "chain"

    def test_run_sets_selected_pattern_in_metadata(self):
        a = Agent(provider=self._provider())
        result = a.run("Hello?")
        assert result.metadata["pattern"] == "react"

    def test_run_preserves_existing_pattern_metadata(self):
        from brain.patterns.base import PatternResult

        class StubPattern:
            def run(self, task, **kwargs):
                return PatternResult(answer="ok", metadata={"pattern": "inner"})

        a = Agent(provider=self._provider())
        a._build = lambda task: StubPattern()
        a._last_pattern_used = "react"
        result = a.run("Hello?")
        assert result.metadata["pattern"] == "inner"

    def test_run_hitl(self):
        p = self._provider()
        a = Agent(pattern="hitl", provider=p)
        result = a.run("Do something risky")
        assert result.ok

    def test_unknown_pattern_hint_falls_back_to_react(self):
        p = self._provider()
        a = Agent(pattern="totally_unknown_xyz", provider=p)
        result = a.run("Hello?")
        assert result.ok
        assert a.last_pattern_used == "react"

    def test_last_pattern_used_none_before_run(self):
        a = Agent()
        assert a.last_pattern_used is None


# ---------------------------------------------------------------------------
# stream() interface
# ---------------------------------------------------------------------------


class TestAgentStream:
    def test_stream_yields_events(self):
        p = MockProvider(responses=["Final Answer: Done."])
        a = Agent(provider=p)
        events = list(a.stream("Tell me something"))
        assert len(events) > 0

    def test_stream_sets_last_pattern(self):
        p = MockProvider(responses=["Final Answer: Done."])
        a = Agent(provider=p)
        list(a.stream("Tell me something"))
        assert a.last_pattern_used == "stream"

    def test_stream_with_tools(self):
        p = MockProvider(responses=["Final Answer: Done."])
        a = Agent(tools={"noop": lambda q: q}, provider=p)
        events = list(a.stream("Go"))
        assert len(events) > 0


# ---------------------------------------------------------------------------
# arun() interface
# ---------------------------------------------------------------------------


class TestAgentArun:
    async def test_arun_returns_result(self):
        p = MockProvider(responses=["Final Answer: async ok."])
        a = Agent(provider=p)
        result = await a.arun("Async question?")
        assert result.ok

    async def test_arun_sets_pattern(self):
        p = MockProvider(responses=["Final Answer: done."])
        a = Agent(provider=p)
        await a.arun("Async question?")
        assert a.last_pattern_used == "async_react"


# ---------------------------------------------------------------------------
# Default provider (LocalEchoProvider when none given)
# ---------------------------------------------------------------------------


class TestDefaultProvider:
    def test_runs_without_explicit_provider(self):
        a = Agent()
        result = a.run("Hello?")
        assert result.ok

    def test_stream_without_explicit_provider(self):
        a = Agent()
        events = list(a.stream("Hello?"))
        assert len(events) > 0


# ---------------------------------------------------------------------------
# Import from brain.patterns
# ---------------------------------------------------------------------------


def test_agent_importable_from_brain_patterns():
    from brain.patterns import Agent as A

    assert A is Agent


def test_agent_in_all():
    import brain.patterns as bp

    assert "Agent" in bp.__all__
