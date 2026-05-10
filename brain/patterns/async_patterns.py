"""Async agent patterns — non-blocking, asyncio-native.

All sync patterns wrap their blocking ``run()`` call in ``asyncio.to_thread()``
so they never block the event loop.  ``AsyncRAGAgent`` additionally accepts an
async retriever.  ``run_concurrent()`` runs N ``(pattern, task)`` pairs with
``asyncio.gather()`` — the main performance win over the sync counterparts.

Usage — basic::

    import asyncio
    from brain.patterns.async_patterns import AsyncReActAgent

    agent = AsyncReActAgent(tools={"search": lambda q: f"[result: {q}]"})
    result = await agent.run("What is RAG?")
    print(result.answer)

Usage — concurrent::

    from brain.patterns.async_patterns import AsyncReActAgent, AsyncRAGAgent, run_concurrent

    agents_tasks = [
        (AsyncReActAgent(tools={"search": web_search}), "Latest AI safety papers"),
        (AsyncRAGAgent(retriever=db_retriever),         "Our Q1 auth decisions"),
        (AsyncReActAgent(tools={"calc": calculator}),   "What is 2^32?"),
    ]
    results = await run_concurrent(agents_tasks)
    for r in results:
        print(r.answer)

Usage — FastAPI::

    from fastapi import FastAPI
    from brain.patterns.async_patterns import AsyncReActAgent

    app = FastAPI()
    _agent = AsyncReActAgent(tools={"search": my_search})

    @app.get("/ask")
    async def ask(q: str):
        result = await _agent.run(q)
        return {"answer": result.answer, "ok": result.ok}

Usage — async retriever::

    from brain.patterns.async_patterns import AsyncRAGAgent

    async def async_retriever(query: str, top_k: int = 3) -> list[str]:
        rows = await db.fetch(f"SELECT text FROM docs WHERE ... LIMIT {top_k}")
        return [r.text for r in rows]

    agent = AsyncRAGAgent(retriever=async_retriever)
    result = await agent.run("What is our SLA?")
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from .base import BasePattern, PatternResult

logger = logging.getLogger(__name__)

# Async retriever: (query, top_k) -> list[str]  (may be sync or async)
AsyncRetriever = Callable[..., Any]


# ---------------------------------------------------------------------------
# AsyncBasePattern
# ---------------------------------------------------------------------------


class AsyncBasePattern:
    """Base class for all async patterns.

    Subclasses must implement ``async def run(self, task, **kwargs) -> PatternResult``.
    """

    async def run(self, task: str, **kwargs: Any) -> PatternResult:
        raise NotImplementedError

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"


# ---------------------------------------------------------------------------
# Internal helper
# ---------------------------------------------------------------------------


async def _run_in_thread(sync_fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a sync callable in a thread pool without blocking the event loop."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, lambda: sync_fn(*args, **kwargs))


async def _call_retriever(retriever: AsyncRetriever, query: str, top_k: int) -> list[str]:
    """Call a retriever that may be sync or async."""
    if asyncio.iscoroutinefunction(retriever):
        return await retriever(query, top_k)
    return await _run_in_thread(retriever, query, top_k)


# ---------------------------------------------------------------------------
# AsyncReActAgent
# ---------------------------------------------------------------------------


class AsyncReActAgent(AsyncBasePattern):
    """Async ReAct agent.

    Wraps the sync ``ReActAgent`` so it never blocks the event loop.
    All constructor arguments are forwarded unchanged to ``ReActAgent``;
    see that class for the full parameter reference.
    """

    def __init__(self, **kwargs: Any) -> None:
        from .react import ReActAgent

        self._inner = ReActAgent(**kwargs)

    async def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Run ReAct asynchronously.

        Args:
            task: The question or instruction for the agent.

        Returns:
            PatternResult — same as the sync ReActAgent.
        """
        return await _run_in_thread(self._inner.run, task, **kwargs)


# ---------------------------------------------------------------------------
# AsyncReflexionAgent
# ---------------------------------------------------------------------------


class AsyncReflexionAgent(AsyncBasePattern):
    """Async Reflexion agent.

    Wraps the sync ``ReflexionAgent`` so it never blocks the event loop.
    All constructor arguments are forwarded unchanged to ``ReflexionAgent``;
    see that class for the full parameter reference.
    """

    def __init__(self, **kwargs: Any) -> None:
        from .reflexion import ReflexionAgent

        self._inner = ReflexionAgent(**kwargs)

    async def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Run Reflexion asynchronously."""
        return await _run_in_thread(self._inner.run, task, **kwargs)


# ---------------------------------------------------------------------------
# AsyncRAGAgent
# ---------------------------------------------------------------------------


class AsyncRAGAgent(AsyncBasePattern):
    """Async RAG agent — supports both sync and async retrievers.

    Unlike the sync ``RAGAgent``, the retriever may be an ``async def`` function.
    The LLM call is still dispatched via ``asyncio.to_thread()`` to avoid blocking.

    Args:
        retriever: ``(query, top_k) -> list[str]`` — may be sync or ``async def``.
        provider: LLMProvider instance; defaults to LocalEchoProvider.
        top_k: Number of chunks to retrieve.
        include_sources: If True, include retrieved chunks in ``result.metadata["sources"]``.
    """

    def __init__(
        self,
        retriever: AsyncRetriever,
        provider: Any = None,
        top_k: int = 3,
        include_sources: bool = False,
    ) -> None:
        self._retriever = retriever
        self._top_k = top_k
        self._include_sources = include_sources
        self._provider = provider

    def _get_provider(self) -> Any:
        if self._provider is not None:
            return self._provider
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()

    async def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Run RAG asynchronously.

        Retrieves chunks concurrently with any other async work happening in the
        event loop, then generates the answer in a thread pool.

        Args:
            task: The question or instruction for the agent.

        Returns:
            PatternResult with ``metadata["sources"]`` when ``include_sources=True``.
        """
        # Retrieve (async-safe)
        try:
            chunks = await _call_retriever(self._retriever, task, self._top_k)
        except Exception as exc:  # noqa: BLE001
            logger.warning("AsyncRAGAgent: retriever raised: %s", exc)
            chunks = []

        # Build context string
        context = "\n\n".join(f"[{i + 1}] {c}" for i, c in enumerate(chunks)) if chunks else ""

        provider = self._get_provider()

        if not context:
            system = "You are a helpful assistant. Answer based on your knowledge."
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": task},
            ]
        else:
            system = (
                "You are a helpful assistant. Answer using ONLY the provided context. "
                "If the context does not contain the answer, say so."
            )
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {task}"},
            ]

        try:
            llm_result = await _run_in_thread(
                provider.generate, messages, tools=[], tool_choice="none"
            )
            answer = llm_result.text.strip()
        except Exception as exc:  # noqa: BLE001
            return PatternResult(answer="", ok=False, error=str(exc))

        meta: dict[str, Any] = {"chunks_retrieved": len(chunks)}
        if self._include_sources:
            meta["sources"] = chunks

        return PatternResult(answer=answer, iterations=1, metadata=meta)


# ---------------------------------------------------------------------------
# AsyncPlanAndExecuteAgent
# ---------------------------------------------------------------------------


class AsyncPlanAndExecuteAgent(AsyncBasePattern):
    """Async Plan-and-Execute agent.

    Wraps the sync ``PlanAndExecuteAgent`` so it never blocks the event loop.
    All constructor arguments are forwarded unchanged to ``PlanAndExecuteAgent``;
    see that class for the full parameter reference.
    """

    def __init__(self, **kwargs: Any) -> None:
        from .plan_execute import PlanAndExecuteAgent

        self._inner = PlanAndExecuteAgent(**kwargs)

    async def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Run Plan-and-Execute asynchronously."""
        return await _run_in_thread(self._inner.run, task, **kwargs)


# ---------------------------------------------------------------------------
# AsyncPatternChain
# ---------------------------------------------------------------------------


class AsyncPatternChain(AsyncBasePattern):
    """Run async patterns sequentially, piping each result's answer to the next.

    Each step awaits the previous one — use ``run_concurrent()`` if you need
    independent patterns to run in parallel.

    Args:
        patterns: Ordered list of ``AsyncBasePattern`` or ``BasePattern`` instances.
            Sync patterns are automatically wrapped via ``asyncio.to_thread()``.
        transform_fn: ``async (result, step_index) -> str`` — produces the next task.
            Defaults to passing ``result.answer`` through. May be sync or async.
        stop_on_failure: Stop if any step returns ``ok=False``. Default: True.
    """

    def __init__(
        self,
        patterns: list[AsyncBasePattern | BasePattern],
        transform_fn: Callable[..., Any] | None = None,
        stop_on_failure: bool = True,
    ) -> None:
        if not patterns:
            raise ValueError("AsyncPatternChain requires at least one pattern")
        self._patterns = patterns
        self._transform_fn = transform_fn
        self._stop_on_failure = stop_on_failure

    async def _step_run(self, pattern: Any, task: str) -> PatternResult:
        if isinstance(pattern, AsyncBasePattern):
            return await pattern.run(task)
        return await _run_in_thread(pattern.run, task)

    async def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Execute the chain sequentially, awaiting each step.

        Returns:
            PatternResult from the final pattern, with ``metadata["chain_steps"]``.
        """
        chain_steps: list[dict[str, Any]] = []
        current_task = task
        total_iterations = 0

        for i, pattern in enumerate(self._patterns):
            name = type(pattern).__name__
            try:
                result = await self._step_run(pattern, current_task)
            except Exception as exc:  # noqa: BLE001
                chain_steps.append({"step": i, "pattern": name, "ok": False, "error": str(exc)})
                if self._stop_on_failure:
                    return PatternResult(
                        answer="",
                        ok=False,
                        error=f"Step {i} ({name}) raised: {exc}",
                        iterations=total_iterations,
                        metadata={"chain_steps": chain_steps},
                    )
                continue

            chain_steps.append(
                {
                    "step": i,
                    "pattern": name,
                    "answer": result.answer,
                    "ok": result.ok,
                    "iterations": result.iterations,
                    "error": result.error,
                }
            )
            total_iterations += result.iterations

            if not result.ok and self._stop_on_failure:
                return PatternResult(
                    answer=result.answer,
                    ok=False,
                    error=f"Step {i} ({name}) failed: {result.error}",
                    iterations=total_iterations,
                    metadata={"chain_steps": chain_steps},
                )

            if i < len(self._patterns) - 1:
                if self._transform_fn is not None:
                    try:
                        if asyncio.iscoroutinefunction(self._transform_fn):
                            current_task = await self._transform_fn(result, i)
                        else:
                            current_task = self._transform_fn(result, i)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("AsyncPatternChain: transform_fn raised: %s", exc)
                        current_task = result.answer
                else:
                    current_task = result.answer

        last = chain_steps[-1] if chain_steps else {}
        return PatternResult(
            answer=last.get("answer", ""),
            ok=all(s.get("ok", False) for s in chain_steps),
            iterations=total_iterations,
            metadata={"chain_steps": chain_steps, "chain_length": len(self._patterns)},
        )


# ---------------------------------------------------------------------------
# AsyncPatternRouter
# ---------------------------------------------------------------------------


class AsyncPatternRouter(AsyncBasePattern):
    """Route a task to one of several async patterns based on a routing function.

    Args:
        routes: Dict mapping label → ``AsyncBasePattern`` or ``BasePattern``.
        route_fn: Sync or async callable ``(task) -> label``.
        default: Fallback label if the route is unknown.
    """

    def __init__(
        self,
        routes: dict[str, AsyncBasePattern | BasePattern],
        route_fn: Callable[..., Any],
        default: str | None = None,
    ) -> None:
        if not routes:
            raise ValueError("AsyncPatternRouter requires at least one route")
        self._routes = routes
        self._route_fn = route_fn
        self._default = default

    async def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Route and run asynchronously."""
        try:
            if asyncio.iscoroutinefunction(self._route_fn):
                label = await self._route_fn(task)
            else:
                label = self._route_fn(task)
        except Exception as exc:  # noqa: BLE001
            logger.warning("AsyncPatternRouter: route_fn raised: %s", exc)
            label = self._default or ""

        pattern = self._routes.get(label)
        if pattern is None and self._default:
            label = self._default
            pattern = self._routes.get(self._default)

        if pattern is None:
            return PatternResult(
                answer="",
                ok=False,
                error=f"AsyncPatternRouter: unknown route {label!r}. "
                f"Available: {list(self._routes)}",
                metadata={"route": label, "available_routes": list(self._routes)},
            )

        if isinstance(pattern, AsyncBasePattern):
            result = await pattern.run(task, **kwargs)
        else:
            result = await _run_in_thread(pattern.run, task, **kwargs)

        result.metadata["route"] = label
        result.metadata["pattern"] = type(pattern).__name__
        result.metadata["available_routes"] = list(self._routes)
        return result


# ---------------------------------------------------------------------------
# run_concurrent — the main concurrency primitive
# ---------------------------------------------------------------------------


async def run_concurrent(
    agents_tasks: list[tuple[AsyncBasePattern | BasePattern, str]],
    *,
    return_exceptions: bool = False,
) -> list[PatternResult]:
    """Run multiple ``(pattern, task)`` pairs concurrently with ``asyncio.gather()``.

    This is the primary concurrency primitive — equivalent to
    ``MultiAgentOrchestrator`` but fully async and composable.

    Args:
        agents_tasks: List of ``(pattern, task)`` tuples. Patterns may be
            ``AsyncBasePattern`` or sync ``BasePattern`` (auto-wrapped).
        return_exceptions: If True, failed patterns return a ``PatternResult``
            with ``ok=False`` instead of propagating the exception.
            Default: False (exceptions propagate).

    Returns:
        List of ``PatternResult`` in the same order as ``agents_tasks``.

    Example::

        results = await run_concurrent([
            (AsyncReActAgent(tools={"search": web}), "What is RAG?"),
            (AsyncRAGAgent(retriever=db_fn),         "Our Q1 decisions"),
            (AsyncReflexionAgent(max_iterations=2),  "Explain transformers"),
        ])
        for r in results:
            print(r.answer)
    """

    async def _one(pattern: Any, task: str) -> PatternResult:
        try:
            if isinstance(pattern, AsyncBasePattern):
                return await pattern.run(task)
            return await _run_in_thread(pattern.run, task)
        except Exception as exc:  # noqa: BLE001
            if return_exceptions:
                return PatternResult(answer="", ok=False, error=str(exc))
            raise

    coros = [_one(p, t) for p, t in agents_tasks]
    return list(await asyncio.gather(*coros))
