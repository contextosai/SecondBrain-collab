"""Tests for brain.patterns.async_patterns — async agent patterns."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from brain.patterns.async_patterns import (
    AsyncBasePattern,
    AsyncPatternChain,
    AsyncPatternRouter,
    AsyncPlanAndExecuteAgent,
    AsyncRAGAgent,
    AsyncReActAgent,
    AsyncReflexionAgent,
    run_concurrent,
)
from brain.patterns.base import BasePattern, PatternResult
from brain.providers.base import LLMProvider, ProviderResult


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mock_provider(*responses: str) -> LLMProvider:
    p = MagicMock(spec=LLMProvider)
    p.generate.side_effect = [ProviderResult(text=r) for r in responses]
    return p


def _ok_sync_pattern(answer: str = "sync answer") -> BasePattern:
    p = MagicMock(spec=BasePattern)
    p.run.return_value = PatternResult(answer=answer, ok=True, iterations=1)
    return p


def _ok_async_pattern(answer: str = "async answer") -> AsyncBasePattern:
    class _P(AsyncBasePattern):
        async def run(self, task: str, **kw):
            return PatternResult(answer=answer, ok=True, iterations=1)

    return _P()


def _fail_async_pattern(error: str = "fail") -> AsyncBasePattern:
    class _P(AsyncBasePattern):
        async def run(self, task: str, **kw):
            return PatternResult(answer="", ok=False, error=error)

    return _P()


def _raise_async_pattern() -> AsyncBasePattern:
    class _P(AsyncBasePattern):
        async def run(self, task: str, **kw):
            raise RuntimeError("async pattern exploded")

    return _P()


# ---------------------------------------------------------------------------
# AsyncBasePattern
# ---------------------------------------------------------------------------


class TestAsyncBasePattern:
    async def test_run_raises_not_implemented(self):
        with pytest.raises(NotImplementedError):
            await AsyncBasePattern().run("task")

    def test_repr(self):
        class MyPattern(AsyncBasePattern):
            async def run(self, task, **kw):
                return PatternResult(answer="")

        assert "MyPattern" in repr(MyPattern())


# ---------------------------------------------------------------------------
# AsyncReActAgent
# ---------------------------------------------------------------------------


class TestAsyncReActAgent:
    async def test_run_returns_pattern_result(self):
        provider = _mock_provider("Final Answer: Paris")
        agent = AsyncReActAgent(provider=provider)
        result = await agent.run("Capital of France?")
        assert result.answer == "Paris"
        assert result.ok is True

    async def test_run_with_tool(self):
        provider = _mock_provider(
            "Thought: check\nAction: echo\nAction Input: hello",
            "Final Answer: done",
        )
        agent = AsyncReActAgent(
            tools={"echo": lambda x: x.upper()},
            provider=provider,
        )
        result = await agent.run("Echo hello")
        assert result.ok is True

    async def test_default_provider_offline(self):
        agent = AsyncReActAgent()
        result = await agent.run("hello")
        assert isinstance(result, PatternResult)

    async def test_run_is_non_blocking(self):
        """Multiple agents can run concurrently."""
        provider1 = _mock_provider("Final Answer: A")
        provider2 = _mock_provider("Final Answer: B")
        a1 = AsyncReActAgent(provider=provider1)
        a2 = AsyncReActAgent(provider=provider2)
        r1, r2 = await asyncio.gather(a1.run("q1"), a2.run("q2"))
        assert r1.answer == "A"
        assert r2.answer == "B"

    async def test_error_propagated(self):
        provider = MagicMock(spec=LLMProvider)
        provider.generate.side_effect = RuntimeError("timeout")
        agent = AsyncReActAgent(provider=provider)
        result = await agent.run("task")
        assert result.ok is False


# ---------------------------------------------------------------------------
# AsyncReflexionAgent
# ---------------------------------------------------------------------------


class TestAsyncReflexionAgent:
    async def test_run_returns_result(self):
        provider = _mock_provider(
            "Initial answer",
            "VERDICT: PASS\nISSUES: none\nSUGGESTION: none",
        )
        agent = AsyncReflexionAgent(provider=provider, max_iterations=1)
        result = await agent.run("Explain gravity")
        assert isinstance(result, PatternResult)
        assert result.ok is True

    async def test_offline(self):
        agent = AsyncReflexionAgent()
        result = await agent.run("hello")
        assert isinstance(result, PatternResult)


# ---------------------------------------------------------------------------
# AsyncPlanAndExecuteAgent
# ---------------------------------------------------------------------------


class TestAsyncPlanAndExecuteAgent:
    async def test_run_returns_result(self):
        provider = _mock_provider(
            '["Step 1", "Step 2"]',
            "Result of step 1",
            "Result of step 2",
            "Final synthesis",
        )
        agent = AsyncPlanAndExecuteAgent(provider=provider)
        result = await agent.run("Research something")
        assert isinstance(result, PatternResult)

    async def test_offline(self):
        agent = AsyncPlanAndExecuteAgent()
        result = await agent.run("Plan a task")
        assert isinstance(result, PatternResult)


# ---------------------------------------------------------------------------
# AsyncRAGAgent
# ---------------------------------------------------------------------------


class TestAsyncRAGAgent:
    async def test_sync_retriever(self):
        corpus = ["RAG is retrieval-augmented generation.", "It was proposed in 2020."]

        def retriever(_query, k=3):
            return corpus[:k]

        provider = _mock_provider("RAG stands for retrieval-augmented generation.")
        agent = AsyncRAGAgent(retriever=retriever, provider=provider)
        result = await agent.run("What is RAG?")
        assert result.ok is True
        assert result.answer == "RAG stands for retrieval-augmented generation."

    async def test_async_retriever(self):
        corpus = ["Async retriever chunk 1", "Async retriever chunk 2"]

        async def async_retriever(q: str, k: int = 3) -> list[str]:
            await asyncio.sleep(0)  # simulate async I/O
            return corpus[:k]

        provider = _mock_provider("Answer from async retriever context")
        agent = AsyncRAGAgent(retriever=async_retriever, provider=provider)
        result = await agent.run("What is in the corpus?")
        assert result.ok is True

    async def test_retriever_exception_graceful(self):
        def bad_retriever(q, k=3):
            raise ConnectionError("db down")

        provider = _mock_provider("Fallback answer")
        agent = AsyncRAGAgent(retriever=bad_retriever, provider=provider)
        result = await agent.run("anything")
        # Should still complete (with no context)
        assert isinstance(result, PatternResult)

    async def test_async_retriever_exception_graceful(self):
        async def bad_async_retriever(q, k=3):
            raise TimeoutError("slow db")

        provider = _mock_provider("Fallback")
        agent = AsyncRAGAgent(retriever=bad_async_retriever, provider=provider)
        result = await agent.run("anything")
        assert isinstance(result, PatternResult)

    async def test_include_sources(self):
        corpus = ["chunk A", "chunk B"]

        def retriever(_query, k=3):
            return corpus[:k]

        provider = _mock_provider("An answer")
        agent = AsyncRAGAgent(retriever=retriever, provider=provider, include_sources=True)
        result = await agent.run("question")
        assert "sources" in result.metadata
        assert result.metadata["sources"] == corpus[:3]

    async def test_chunks_retrieved_in_metadata(self):
        corpus = ["a", "b", "c"]

        def retriever(_query, k=3):
            return corpus[:k]

        provider = _mock_provider("answer")
        agent = AsyncRAGAgent(retriever=retriever, provider=provider, top_k=2)
        result = await agent.run("q")
        assert result.metadata["chunks_retrieved"] == 2

    async def test_offline_default_provider(self):
        agent = AsyncRAGAgent(retriever=lambda q, k=3: ["chunk"])
        result = await agent.run("test")
        assert isinstance(result, PatternResult)


# ---------------------------------------------------------------------------
# AsyncPatternChain
# ---------------------------------------------------------------------------


class TestAsyncPatternChain:
    def test_empty_raises(self):
        with pytest.raises(ValueError, match="at least one"):
            AsyncPatternChain([])

    async def test_single_pattern(self):
        chain = AsyncPatternChain([_ok_async_pattern("hello")])
        result = await chain.run("task")
        assert result.answer == "hello"

    async def test_two_patterns_pipe(self):
        p1 = _ok_async_pattern("intermediate")
        p2 = _ok_async_pattern("final")
        chain = AsyncPatternChain([p1, p2])
        result = await chain.run("start")
        assert result.answer == "final"

    async def test_sync_pattern_wrapped(self):
        sync_p = _ok_sync_pattern("from sync")
        chain = AsyncPatternChain([sync_p])
        result = await chain.run("task")
        assert result.answer == "from sync"

    async def test_chain_steps_metadata(self):
        chain = AsyncPatternChain([_ok_async_pattern("a"), _ok_async_pattern("b")])
        result = await chain.run("task")
        steps = result.metadata["chain_steps"]
        assert len(steps) == 2
        assert steps[0]["answer"] == "a"
        assert steps[1]["answer"] == "b"

    async def test_stop_on_failure_default(self):
        p1 = _fail_async_pattern("error")
        p2 = _ok_async_pattern("unreachable")
        chain = AsyncPatternChain([p1, p2])
        result = await chain.run("task")
        assert result.ok is False

    async def test_stop_on_failure_false_continues(self):
        p1 = _fail_async_pattern("error")
        p2 = _ok_async_pattern("still ran")
        chain = AsyncPatternChain([p1, p2], stop_on_failure=False)
        result = await chain.run("task")
        steps = result.metadata["chain_steps"]
        assert len(steps) == 2

    async def test_pattern_exception_handled(self):
        chain = AsyncPatternChain([_raise_async_pattern(), _ok_async_pattern()])
        result = await chain.run("task")
        assert result.ok is False

    async def test_custom_async_transform(self):
        p1 = _ok_async_pattern("raw")
        p2 = _ok_async_pattern("processed")
        received: list[str] = []

        async def track_transform(r, i):
            received.append(r.answer)
            return f"REFINE: {r.answer}"

        chain = AsyncPatternChain([p1, p2], transform_fn=track_transform)
        await chain.run("start")
        assert received == ["raw"]

    async def test_custom_sync_transform(self):
        p1 = _ok_async_pattern("original")
        sent: list[str] = []

        class _TrackP2(AsyncBasePattern):
            async def run(self_inner, task, **kw):
                sent.append(task)
                return PatternResult(answer="done", ok=True)

        chain = AsyncPatternChain([p1, _TrackP2()], transform_fn=lambda r, i: f">>>{r.answer}")
        await chain.run("start")
        assert sent == [">>>original"]


# ---------------------------------------------------------------------------
# AsyncPatternRouter
# ---------------------------------------------------------------------------


class TestAsyncPatternRouter:
    def test_empty_raises(self):
        with pytest.raises(ValueError, match="at least one"):
            AsyncPatternRouter(routes={}, route_fn=lambda t: "x")

    async def test_routes_to_correct_pattern(self):
        p_a = _ok_async_pattern("answer A")
        p_b = _ok_async_pattern("answer B")
        router = AsyncPatternRouter(
            routes={"a": p_a, "b": p_b},
            route_fn=lambda t: "a" if "alpha" in t else "b",
        )
        r = await router.run("alpha task")
        assert r.answer == "answer A"
        assert r.metadata["route"] == "a"

    async def test_async_route_fn(self):
        p = _ok_async_pattern("routed")

        async def async_route(task):
            await asyncio.sleep(0)
            return "main"

        router = AsyncPatternRouter(routes={"main": p}, route_fn=async_route)
        result = await router.run("anything")
        assert result.answer == "routed"

    async def test_unknown_route_without_default(self):
        router = AsyncPatternRouter(
            routes={"a": _ok_async_pattern()},
            route_fn=lambda t: "nonexistent",
        )
        result = await router.run("task")
        assert result.ok is False

    async def test_fallback_default(self):
        p_default = _ok_async_pattern("default answer")
        router = AsyncPatternRouter(
            routes={"main": _ok_async_pattern("main"), "fallback": p_default},
            route_fn=lambda t: "unknown",
            default="fallback",
        )
        result = await router.run("task")
        assert result.answer == "default answer"

    async def test_route_fn_exception_uses_default(self):
        p = _ok_async_pattern("default")
        router = AsyncPatternRouter(
            routes={"default": p},
            route_fn=lambda t: 1 / 0,
            default="default",
        )
        result = await router.run("task")
        assert result.answer == "default"

    async def test_sync_pattern_as_route(self):
        sync_p = _ok_sync_pattern("sync routed")
        router = AsyncPatternRouter(
            routes={"r": sync_p},
            route_fn=lambda t: "r",
        )
        result = await router.run("task")
        assert result.answer == "sync routed"

    async def test_metadata_available_routes(self):
        router = AsyncPatternRouter(
            routes={"a": _ok_async_pattern(), "b": _ok_async_pattern()},
            route_fn=lambda t: "a",
        )
        result = await router.run("t")
        assert set(result.metadata["available_routes"]) == {"a", "b"}


# ---------------------------------------------------------------------------
# run_concurrent
# ---------------------------------------------------------------------------


class TestRunConcurrent:
    async def test_single_pair(self):
        results = await run_concurrent([(_ok_async_pattern("one"), "task")])
        assert len(results) == 1
        assert results[0].answer == "one"

    async def test_multiple_pairs_all_run(self):
        pairs = [
            (_ok_async_pattern("A"), "task1"),
            (_ok_async_pattern("B"), "task2"),
            (_ok_async_pattern("C"), "task3"),
        ]
        results = await run_concurrent(pairs)
        answers = {r.answer for r in results}
        assert answers == {"A", "B", "C"}

    async def test_order_preserved(self):
        """Results are in the same order as input pairs."""
        pairs = [
            (p, f"t{i}")
            for i, p in enumerate(
                [
                    _ok_async_pattern("first"),
                    _ok_async_pattern("second"),
                    _ok_async_pattern("third"),
                ]
            )
        ]
        results = await run_concurrent(pairs)
        assert [r.answer for r in results] == ["first", "second", "third"]

    async def test_sync_patterns_accepted(self):
        sync_p = _ok_sync_pattern("sync result")
        results = await run_concurrent([(sync_p, "task")])
        assert results[0].answer == "sync result"

    async def test_mixed_sync_async(self):
        pairs = [
            (_ok_async_pattern("async"), "t1"),
            (_ok_sync_pattern("sync"), "t2"),
        ]
        results = await run_concurrent(pairs)
        answers = {r.answer for r in results}
        assert answers == {"async", "sync"}

    async def test_exception_propagates_by_default(self):
        with pytest.raises(RuntimeError, match="async pattern exploded"):
            await run_concurrent([(_raise_async_pattern(), "task")])

    async def test_return_exceptions_true(self):
        pairs = [
            (_ok_async_pattern("ok"), "t1"),
            (_raise_async_pattern(), "t2"),
        ]
        results = await run_concurrent(pairs, return_exceptions=True)
        assert len(results) == 2
        assert results[0].ok is True
        assert results[1].ok is False

    async def test_concurrent_execution_faster_than_sequential(self):
        """Verify genuine concurrency: N async patterns finish in ~1x time, not N×time."""
        import time

        async def slow_pattern_fn(task: str) -> PatternResult:
            await asyncio.sleep(0.05)
            return PatternResult(answer="done", ok=True)

        class SlowPattern(AsyncBasePattern):
            async def run(self, task: str, **kw) -> PatternResult:
                return await slow_pattern_fn(task)

        N = 5
        pairs = [(SlowPattern(), f"t{i}") for i in range(N)]
        t0 = time.perf_counter()
        results = await run_concurrent(pairs)
        elapsed = time.perf_counter() - t0

        assert all(r.ok for r in results)
        # 5 × 50ms sequential = 250ms; concurrent should finish in ~60ms
        assert elapsed < 0.20, f"Expected <200ms for concurrent run, got {elapsed * 1000:.0f}ms"

    async def test_empty_list(self):
        results = await run_concurrent([])
        assert results == []
