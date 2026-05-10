"""Unified Agent — auto-selects the best pattern for a given task.

`Agent` is the highest-level entry point in `brain.patterns`.  It inspects
the task text and keyword hints to pick the right pattern, then delegates to
it.  You can override the selection at any time.

Quick start::

    from brain.patterns import Agent

    # Let the agent decide
    result = Agent().run("What is retrieval-augmented generation?")
    print(result.answer)

    # Force a specific pattern
    result = Agent(pattern="rag", retriever=my_retriever).run("What auth is used?")

    # With tools (auto-selects ReAct)
    result = Agent(tools={"search": web_search}).run("Latest AI safety research")

    # Streaming
    for event in Agent(tools={"search": web_search}).stream("News today"):
        print(event.text)

    # Async
    import asyncio
    result = asyncio.run(Agent().arun("Explain transformers"))
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterator

from .base import BasePattern, PatternResult

__all__ = ["Agent"]

# ---------------------------------------------------------------------------
# Pattern selector
# ---------------------------------------------------------------------------

_PLAN_WORDS = re.compile(
    r"\b(research|plan|steps?|how to|analyse|analyze|investigate|outline|schedule|roadmap)\b",
    re.IGNORECASE,
)
_RAG_WORDS = re.compile(
    r"\b(according to|based on|in (my|our|the) (docs?|notes?|vault|knowledge|files?)|"
    r"what does .*(say|state|mention)|look up|find in)\b",
    re.IGNORECASE,
)
_REFLEXION_WORDS = re.compile(
    r"\b(review|critique|improve|refine|rewrite|evaluate|check|proofread|"
    r"quality|best|optimal|correct)\b",
    re.IGNORECASE,
)


def _select_pattern(
    task: str,
    tools: dict[str, Any] | None,
    retriever: Any,
    pattern_hint: str | None,
) -> str:
    """Choose the best pattern name for the given task."""
    if pattern_hint:
        return pattern_hint.lower()
    if retriever is not None:
        return "rag"
    if tools:
        if _PLAN_WORDS.search(task):
            return "plan"
        return "react"
    if _RAG_WORDS.search(task):
        return "rag"
    if _REFLEXION_WORDS.search(task):
        return "reflexion"
    if _PLAN_WORDS.search(task):
        return "plan"
    return "react"


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class Agent:
    """Unified agent that delegates to the best :mod:`brain.patterns` pattern.

    Parameters
    ----------
    pattern:
        Force a specific pattern: ``"react"``, ``"plan"``, ``"reflexion"``,
        ``"rag"``, ``"stream"``, ``"hitl"``, ``"chain"``, ``"multi"``.
        If ``None`` (default), the pattern is auto-selected from the task text.
    tools:
        Tool dict ``{name: callable}`` forwarded to tool-using patterns.
        Providing tools defaults the auto-selector to ``ReActAgent``.
    retriever:
        Callable ``(query, top_k) -> list[str]`` forwarded to ``RAGAgent``
        and ``PatternChain``.  Providing a retriever defaults to ``RAGAgent``.
    provider:
        Any :class:`~brain.providers.base.LLMProvider`.  Defaults to
        ``LocalEchoProvider`` (offline, no API key needed).
    review_fn:
        Approval function for ``HITLAgent``.  Defaults to ``allow_all``.
    max_steps:
        Maximum ReAct / HITL steps (default 6).
    max_iterations:
        Maximum Reflexion critique cycles (default 2).
    max_plan_steps:
        Maximum plan decomposition steps (default 4).
    top_k:
        RAG retrieval chunk count (default 5).
    chain:
        List of pattern names for ``PatternChain``, e.g. ``["rag", "reflexion"]``.

    Examples
    --------
    >>> from brain.patterns import Agent
    >>> result = Agent().run("What is RAG?")
    >>> print(result.answer)

    >>> result = Agent(tools={"search": my_search}).run("Latest AI safety news")

    >>> result = Agent(retriever=db_fn).run("What auth does our API use?")

    >>> result = Agent(pattern="plan").run("How do I deploy a FastAPI app?")
    """

    def __init__(
        self,
        *,
        pattern: str | None = None,
        tools: dict[str, Callable[..., Any]] | None = None,
        retriever: Callable[..., Any] | None = None,
        provider: Any | None = None,
        review_fn: Callable[..., Any] | None = None,
        max_steps: int = 6,
        max_iterations: int = 2,
        max_plan_steps: int = 4,
        top_k: int = 5,
        chain: list[str] | None = None,
    ) -> None:
        self._pattern_hint = pattern
        self._tools = tools or {}
        self._retriever = retriever
        self._provider = provider
        self._review_fn = review_fn
        self._max_steps = max_steps
        self._max_iterations = max_iterations
        self._max_plan_steps = max_plan_steps
        self._top_k = top_k
        self._chain = chain
        self._last_pattern_used: str | None = None

    @property
    def last_pattern_used(self) -> str | None:
        """Name of the pattern used in the most recent :meth:`run` call."""
        return self._last_pattern_used

    # ------------------------------------------------------------------
    # Pattern factory
    # ------------------------------------------------------------------

    def _make_provider(self) -> Any:
        if self._provider is not None:
            return self._provider
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()

    def _build(self, task: str) -> BasePattern:
        """Build the concrete pattern instance for ``task``."""
        if self._chain:
            return self._build_chain(self._chain)

        name = _select_pattern(task, self._tools or None, self._retriever, self._pattern_hint)
        self._last_pattern_used = name
        provider = self._make_provider()

        if name in ("react", "re"):
            from .react import ReActAgent

            return ReActAgent(
                tools=self._tools,
                provider=provider,
                max_steps=self._max_steps,
            )
        if name in ("plan", "plan_execute"):
            from .plan_execute import PlanAndExecuteAgent

            return PlanAndExecuteAgent(
                provider=provider,
                max_plan_steps=self._max_plan_steps,
            )
        if name in ("reflexion", "ref"):
            from .reflexion import ReflexionAgent

            return ReflexionAgent(
                provider=provider,
                max_iterations=self._max_iterations,
            )
        if name in ("rag",):
            from .rag import RAGAgent

            retriever = self._retriever or (lambda q, k=self._top_k: [])
            return RAGAgent(
                retriever=retriever,
                provider=provider,
                top_k=self._top_k,
            )
        if name in ("multi", "orchestrator"):
            from .multi_agent import MultiAgentOrchestrator

            return MultiAgentOrchestrator(provider=provider)
        if name in ("hitl",):
            from .human_in_loop import HITLAgent, allow_all

            return HITLAgent(
                tools=self._tools,
                provider=provider,
                max_steps=self._max_steps,
                review_fn=self._review_fn or allow_all,
            )
        if name in ("stream", "streaming"):
            from .streaming import StreamingReActAgent

            return StreamingReActAgent(
                tools=self._tools,
                provider=provider,
                max_steps=self._max_steps,
            )
        # Unknown hint — fall back to ReAct
        from .react import ReActAgent

        self._last_pattern_used = "react"
        return ReActAgent(tools=self._tools, provider=provider, max_steps=self._max_steps)

    def _build_chain(self, names: list[str]) -> BasePattern:
        """Build a PatternChain from a list of pattern names."""
        from .compose import PatternChain

        provider = self._make_provider()
        patterns: list[BasePattern] = []
        for name in names:
            tmp = Agent(
                pattern=name,
                tools=self._tools,
                retriever=self._retriever,
                provider=provider,
                max_steps=self._max_steps,
                max_iterations=self._max_iterations,
                max_plan_steps=self._max_plan_steps,
                top_k=self._top_k,
            )
            patterns.append(tmp._build(""))
        self._last_pattern_used = "chain"
        return PatternChain(patterns)

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Run the best pattern for ``task`` and return a :class:`PatternResult`.

        Args:
            task: Natural-language task description.
            **kwargs: Forwarded to the underlying pattern's ``run()`` method.

        Returns:
            :class:`~brain.patterns.base.PatternResult`.
        """
        inner = self._build(task)
        result = inner.run(task, **kwargs)
        result.metadata.setdefault("pattern", self._last_pattern_used)
        return result

    def stream(self, task: str) -> Iterator[Any]:
        """Stream events from a :class:`~brain.patterns.StreamingReActAgent`.

        Forces ``pattern="stream"`` regardless of auto-selection.

        Args:
            task: Natural-language task description.

        Yields:
            :class:`~brain.patterns.PatternEvent` objects.
        """
        from .streaming import StreamingReActAgent

        agent = StreamingReActAgent(
            tools=self._tools,
            provider=self._make_provider(),
            max_steps=self._max_steps,
        )
        self._last_pattern_used = "stream"
        yield from agent.stream(task)

    async def arun(self, task: str, **kwargs: Any) -> PatternResult:
        """Async equivalent of :meth:`run` using ``AsyncReActAgent``.

        For full async pattern support (RAG, chain, etc.) use the
        ``Async*`` classes directly.

        Args:
            task: Natural-language task description.
            **kwargs: Forwarded to the agent.

        Returns:
            :class:`~brain.patterns.base.PatternResult`.
        """
        from .async_patterns import AsyncReActAgent

        agent = AsyncReActAgent(
            tools=self._tools,
            provider=self._make_provider(),
            max_steps=self._max_steps,
        )
        self._last_pattern_used = "async_react"
        return await agent.run(task, **kwargs)

    # ------------------------------------------------------------------
    # Repr
    # ------------------------------------------------------------------

    def __repr__(self) -> str:  # pragma: no cover
        parts = []
        if self._pattern_hint:
            parts.append(f"pattern={self._pattern_hint!r}")
        if self._tools:
            parts.append(f"tools=[{', '.join(self._tools)!r}]")
        if self._retriever:
            parts.append("retriever=<fn>")
        return f"Agent({', '.join(parts)})"
