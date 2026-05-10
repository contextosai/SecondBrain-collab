"""Testing utilities for brain.patterns agents.

First-class support for writing deterministic, fast, zero-API-key tests
against any pattern.

Quick start::

    from brain.patterns import ReActAgent
    from brain.patterns.testing import MockProvider, assert_answer_contains

    provider = MockProvider(responses=[
        "Thought: I should search\\nAction: search\\nAction Input: RAG\\nObservation: ...",
        "Final Answer: RAG stands for Retrieval-Augmented Generation.",
    ])

    agent = ReActAgent(tools={"search": lambda q: f"[{q}]"}, provider=provider)
    result = agent.run("What is RAG?")
    assert_answer_contains(result, "retrieval")

Alternatively use the high-level ``AgentHarness`` fixture::

    with AgentHarness(responses=["Final Answer: Hello"]) as harness:
        result = harness.react("Say hello", tools={"noop": lambda q: q})
        harness.assert_ok(result)
        harness.assert_answer_contains(result, "hello")
        harness.assert_tool_called(result, "noop")  # if applicable
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterator

from brain.providers.base import LLMProvider, ProviderResult, StreamEvent

__all__ = [
    "MockProvider",
    "RecordingProvider",
    "AgentHarness",
    "assert_ok",
    "assert_answer_contains",
    "assert_tool_called",
    "assert_steps_taken",
    "assert_iterations",
    "capture_events",
]


# ---------------------------------------------------------------------------
# MockProvider
# ---------------------------------------------------------------------------


class MockProvider(LLMProvider):
    """Deterministic provider that replays a fixed list of responses.

    Each ``generate()`` call consumes one response from the ``responses``
    list (cycling if ``cycle=True``).  Responses may contain ReAct-style
    ``Thought/Action/Final Answer`` strings — patterns parse them exactly
    as they would parse real LLM output.

    Args:
        responses: List of strings returned by successive ``generate()``
            calls.
        cycle: If ``True``, restart from the beginning when the list is
            exhausted (default: ``False`` — repeats the last response).
        model_name: Provider name reported via ``name`` property.
    """

    def __init__(
        self,
        responses: list[str] | None = None,
        *,
        cycle: bool = False,
        model_name: str = "mock",
    ) -> None:
        self._responses = list(responses or ["Final Answer: [mock response]"])
        self._cycle = cycle
        self._model_name = model_name
        self._call_count = 0
        self._call_log: list[dict[str, Any]] = []

    @property
    def name(self) -> str:
        return f"mock:{self._model_name}"

    @property
    def call_count(self) -> int:
        """Number of times ``generate()`` has been called."""
        return self._call_count

    @property
    def call_log(self) -> list[dict[str, Any]]:
        """Recorded arguments for every ``generate()`` call."""
        return list(self._call_log)

    def _next_response(self) -> str:
        idx = (
            self._call_count % len(self._responses)
            if self._cycle
            else min(self._call_count, len(self._responses) - 1)
        )
        return self._responses[idx]

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        self._call_log.append(
            {
                "messages": messages,
                "tools": tools,
                "tool_choice": tool_choice,
                "stream": stream,
            }
        )
        text = self._next_response()
        self._call_count += 1
        return ProviderResult(text=text)

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
    ) -> Iterator[StreamEvent]:
        result = self.generate(messages=messages, tools=tools, tool_choice=tool_choice)
        if result.text:
            yield StreamEvent(type="text_delta", text=result.text)
        yield StreamEvent(type="done")

    def reset(self) -> None:
        """Reset call count and log without changing responses."""
        self._call_count = 0
        self._call_log.clear()

    def add_response(self, text: str) -> None:
        """Append a response to the queue."""
        self._responses.append(text)


# ---------------------------------------------------------------------------
# RecordingProvider
# ---------------------------------------------------------------------------


class RecordingProvider(LLMProvider):
    """Wraps any provider and records every call and result.

    Useful for snapshot testing and cost auditing.

    Args:
        provider: The real (or mock) provider to delegate to.
    """

    @dataclass
    class Record:
        """One recorded provider interaction."""

        call_index: int
        messages: list[dict[str, Any]]
        tools: list[dict[str, Any]]
        tool_choice: str
        result_text: str
        input_tokens: int
        output_tokens: int

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider
        self._records: list[RecordingProvider.Record] = []

    @property
    def name(self) -> str:
        return f"recording:{self._provider.name}"

    @property
    def records(self) -> list["RecordingProvider.Record"]:
        """All recorded interactions."""
        return list(self._records)

    @property
    def total_input_tokens(self) -> int:
        return sum(r.input_tokens for r in self._records)

    @property
    def total_output_tokens(self) -> int:
        return sum(r.output_tokens for r in self._records)

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
    ) -> ProviderResult:
        result = self._provider.generate(
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            stream=stream,
            timeout_s=timeout_s,
        )
        self._records.append(
            RecordingProvider.Record(
                call_index=len(self._records),
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
                result_text=result.text,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )
        )
        return result

    def clear(self) -> None:
        """Clear all recorded interactions."""
        self._records.clear()


# ---------------------------------------------------------------------------
# Assertion helpers
# ---------------------------------------------------------------------------


def assert_ok(result: Any) -> None:
    """Assert that a pattern result completed without error.

    Args:
        result: Any :class:`~brain.patterns.base.PatternResult` or
            ``HITLResult``.

    Raises:
        AssertionError: if ``result.ok`` is ``False``.
    """
    if not result.ok:
        msg = f"Pattern run failed: {result.error}"
        raise AssertionError(msg)


def assert_answer_contains(result: Any, *keywords: str) -> None:
    """Assert that the answer contains all given keywords (case-insensitive).

    Args:
        result: Pattern result with an ``answer`` attribute.
        *keywords: One or more strings that must appear in the answer.

    Raises:
        AssertionError: listing all missing keywords.
    """
    answer_lower = (result.answer or "").lower()
    missing = [kw for kw in keywords if kw.lower() not in answer_lower]
    if missing:
        raise AssertionError(f"Answer missing keywords {missing!r}.\nGot: {result.answer[:200]!r}")


def assert_tool_called(result: Any, tool_name: str) -> None:
    """Assert that a specific tool was invoked during the run.

    Checks ``result.steps`` for any step whose ``action`` matches
    ``tool_name``.

    Args:
        result: Pattern result with a ``steps`` attribute.
        tool_name: Name of the expected tool.

    Raises:
        AssertionError: if the tool was never called.
    """
    steps = getattr(result, "steps", []) or []
    called = [s.action for s in steps if hasattr(s, "action")]
    if tool_name not in called:
        raise AssertionError(f"Tool {tool_name!r} was never called.\nTools used: {called!r}")


def assert_steps_taken(result: Any, *, min_steps: int = 0, max_steps: int | None = None) -> None:
    """Assert that the number of steps is within the expected range.

    Args:
        result: Pattern result with ``steps`` and/or ``iterations``.
        min_steps: Minimum number of steps expected (inclusive).
        max_steps: Maximum number of steps expected (inclusive, or ``None``).

    Raises:
        AssertionError: if the count is outside the range.
    """
    count = len(getattr(result, "steps", []) or [])
    if count < min_steps:
        raise AssertionError(f"Expected ≥{min_steps} steps, got {count}")
    if max_steps is not None and count > max_steps:
        raise AssertionError(f"Expected ≤{max_steps} steps, got {count}")


def assert_iterations(result: Any, *, min_iters: int = 1, max_iters: int | None = None) -> None:
    """Assert that ``result.iterations`` is within the expected range.

    Args:
        result: Pattern result with an ``iterations`` attribute.
        min_iters: Minimum iterations expected (inclusive).
        max_iters: Maximum iterations (inclusive, or ``None``).

    Raises:
        AssertionError: if iterations is outside the range.
    """
    iters = getattr(result, "iterations", 0)
    if iters < min_iters:
        raise AssertionError(f"Expected ≥{min_iters} iterations, got {iters}")
    if max_iters is not None and iters > max_iters:
        raise AssertionError(f"Expected ≤{max_iters} iterations, got {iters}")


# ---------------------------------------------------------------------------
# Streaming helper
# ---------------------------------------------------------------------------


def capture_events(agent: Any, task: str) -> list[Any]:
    """Collect all events from a :class:`~brain.patterns.StreamingReActAgent`.

    Args:
        agent: A ``StreamingReActAgent`` (or any pattern with a ``stream()``
            method).
        task: The task string to pass to ``agent.stream()``.

    Returns:
        List of :class:`~brain.patterns.PatternEvent` objects in order.
    """
    return list(agent.stream(task))


# ---------------------------------------------------------------------------
# AgentHarness
# ---------------------------------------------------------------------------


class AgentHarness:
    """High-level test harness — batteries included.

    Bundles a :class:`MockProvider` with factory methods for every pattern
    and assertion helpers on ``self``.

    Usage::

        def test_my_agent():
            with AgentHarness(responses=["Final Answer: 42"]) as h:
                result = h.react("What is 6×7?", tools={"calc": lambda q: "42"})
                h.assert_ok(result)
                h.assert_answer_contains(result, "42")

    Args:
        responses: Forwarded to :class:`MockProvider`.
        cycle: Forwarded to :class:`MockProvider`.
    """

    def __init__(
        self,
        responses: list[str] | None = None,
        *,
        cycle: bool = False,
    ) -> None:
        self.provider = MockProvider(responses=responses, cycle=cycle)
        self._results: list[Any] = []

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------

    def __enter__(self) -> "AgentHarness":
        return self

    def __exit__(self, *_: Any) -> None:
        pass  # nothing to tear down — purely in-process

    # ------------------------------------------------------------------
    # Pattern factories
    # ------------------------------------------------------------------

    def react(
        self,
        task: str,
        *,
        tools: dict[str, Callable[..., Any]] | None = None,
        max_steps: int = 5,
    ) -> Any:
        """Run a :class:`~brain.patterns.ReActAgent` and return its result."""
        from brain.patterns import ReActAgent

        agent = ReActAgent(tools=tools or {}, provider=self.provider, max_steps=max_steps)
        result = agent.run(task)
        self._results.append(result)
        return result

    def rag(
        self,
        task: str,
        *,
        corpus: list[str] | None = None,
        top_k: int = 3,
    ) -> Any:
        """Run a :class:`~brain.patterns.RAGAgent` over ``corpus``."""
        from brain.patterns import RAGAgent

        chunks = corpus or []
        agent = RAGAgent(
            retriever=lambda q, k=top_k: chunks[:k],
            provider=self.provider,
            top_k=top_k,
        )
        result = agent.run(task)
        self._results.append(result)
        return result

    def reflexion(self, task: str, *, max_iterations: int = 2) -> Any:
        """Run a :class:`~brain.patterns.ReflexionAgent`."""
        from brain.patterns import ReflexionAgent

        agent = ReflexionAgent(provider=self.provider, max_iterations=max_iterations)
        result = agent.run(task)
        self._results.append(result)
        return result

    def plan(self, task: str, *, max_plan_steps: int = 3) -> Any:
        """Run a :class:`~brain.patterns.PlanAndExecuteAgent`."""
        from brain.patterns import PlanAndExecuteAgent

        agent = PlanAndExecuteAgent(provider=self.provider, max_plan_steps=max_plan_steps)
        result = agent.run(task)
        self._results.append(result)
        return result

    # ------------------------------------------------------------------
    # Assertion helpers (bound methods for fluent test code)
    # ------------------------------------------------------------------

    def assert_ok(self, result: Any | None = None) -> None:
        """Assert the most recent (or specified) result is ok."""
        target = result if result is not None else (self._results[-1] if self._results else None)
        if target is None:
            raise AssertionError("No result to assert on")
        assert_ok(target)

    def assert_answer_contains(self, result_or_keyword: Any, *extra_keywords: str) -> None:
        """Assert answer contains keywords.

        Accepts either ``(result, kw1, kw2)`` or ``(kw1, kw2)`` (uses last
        result).
        """
        if isinstance(result_or_keyword, str):
            target = self._results[-1] if self._results else None
            keywords = (result_or_keyword, *extra_keywords)
        else:
            target = result_or_keyword
            keywords = extra_keywords
        if target is None:
            raise AssertionError("No result to assert on")
        assert_answer_contains(target, *keywords)

    def assert_tool_called(self, tool_name: str, result: Any | None = None) -> None:
        """Assert that ``tool_name`` was called in the result."""
        target = result if result is not None else (self._results[-1] if self._results else None)
        if target is None:
            raise AssertionError("No result to assert on")
        assert_tool_called(target, tool_name)

    def assert_call_count(self, expected: int) -> None:
        """Assert the mock provider was called exactly ``expected`` times."""
        actual = self.provider.call_count
        if actual != expected:
            raise AssertionError(f"Expected {expected} provider calls, got {actual}")

    @property
    def last_result(self) -> Any | None:
        """The most recent result returned by any factory method."""
        return self._results[-1] if self._results else None

    @property
    def all_results(self) -> list[Any]:
        """All results collected during this harness session."""
        return list(self._results)
