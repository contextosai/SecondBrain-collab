"""Pattern composition — chain and route agent patterns.

Two primitives for building sophisticated multi-step agentic pipelines:

``PatternChain``
    Runs patterns sequentially, piping each result's answer as the next task.
    Equivalent to ``f(g(h(task)))`` for patterns h, g, f.

``PatternRouter``
    Selects a pattern based on a routing function, then runs it.
    Lets you dispatch SQL queries to a RAGAgent while sending open-ended
    questions to a ReActAgent — from a single entry point.

Usage::

    from brain.patterns import ReActAgent, RAGAgent, ReflexionAgent
    from brain.patterns.compose import PatternChain, PatternRouter

    # Chain: retrieve context → self-improve answer
    chain = PatternChain([
        RAGAgent(retriever=my_retriever),
        ReflexionAgent(max_iterations=2),
    ])
    result = chain.run("What is our auth strategy?")
    print(result.answer)
    print(result.metadata["chain_steps"])  # per-pattern answers

    # Router: pick pattern by keyword
    router = PatternRouter(
        routes={
            "sql":      RAGAgent(retriever=db_retriever),
            "research": ReActAgent(tools={"search": web_search}),
        },
        route_fn=lambda task: "sql" if "query" in task.lower() else "research",
        default="research",
    )
    result = router.run("Query the events table for last week")
    print(result.metadata["route"])  # "sql"
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from .base import BasePattern, PatternResult, Step

logger = logging.getLogger(__name__)

# Type for transform functions between chain steps
TransformFn = Callable[[PatternResult, int], str]


def _default_transform(result: PatternResult, step_index: int) -> str:
    """Default inter-step transform: pass the previous answer as the next task."""
    return result.answer


@dataclass
class ChainStepRecord:
    """Metadata for one pattern's execution within a PatternChain run."""

    step_index: int
    pattern_name: str
    task: str
    answer: str
    iterations: int
    ok: bool
    error: str | None = None


class PatternChain(BasePattern):
    """Run patterns sequentially, piping output to input.

    Each pattern receives the previous pattern's ``answer`` as its task
    (or the result of a custom ``transform_fn``). The final ``PatternResult``
    contains the last pattern's answer; full per-step detail is in
    ``result.metadata["chain_steps"]``.

    If any step fails and ``stop_on_failure=True`` (default), the chain
    returns immediately with ``ok=False``. If ``stop_on_failure=False``,
    the raw answer from the failed step is forwarded and the chain continues.

    Args:
        patterns: Ordered list of ``BasePattern`` instances.
        transform_fn: Called as ``transform_fn(result, step_index) -> str`` to
            produce the next task. Defaults to passing ``result.answer`` through.
        stop_on_failure: Stop and return if any pattern returns ``ok=False``.
            Default: True.
    """

    def __init__(
        self,
        patterns: list[BasePattern],
        transform_fn: TransformFn | None = None,
        stop_on_failure: bool = True,
    ) -> None:
        if not patterns:
            raise ValueError("PatternChain requires at least one pattern")
        self.patterns = patterns
        self.transform_fn: TransformFn = transform_fn or _default_transform
        self.stop_on_failure = stop_on_failure

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Execute the chain.

        Args:
            task: Initial input passed to the first pattern.

        Returns:
            PatternResult with the final pattern's answer. ``metadata`` contains:

            - ``chain_steps``: list of ``ChainStepRecord`` dicts
            - ``chain_length``: number of patterns in the chain
        """
        chain_steps: list[ChainStepRecord] = []
        all_steps: list[Step] = []
        current_task = task
        total_iterations = 0

        for i, pattern in enumerate(self.patterns):
            pattern_name = type(pattern).__name__
            logger.debug("PatternChain: step %d/%d — %s", i + 1, len(self.patterns), pattern_name)

            try:
                result = pattern.run(current_task, **kwargs)
            except Exception as exc:  # noqa: BLE001
                logger.warning("PatternChain: step %d (%s) raised: %s", i, pattern_name, exc)
                record = ChainStepRecord(
                    step_index=i,
                    pattern_name=pattern_name,
                    task=current_task,
                    answer="",
                    iterations=0,
                    ok=False,
                    error=str(exc),
                )
                chain_steps.append(record)
                if self.stop_on_failure:
                    return PatternResult(
                        answer="",
                        steps=all_steps,
                        iterations=total_iterations,
                        ok=False,
                        error=f"Step {i} ({pattern_name}) raised: {exc}",
                        metadata={
                            "chain_steps": [_step_to_dict(s) for s in chain_steps],
                            "chain_length": len(self.patterns),
                        },
                    )
                # Continue with empty answer
                current_task = ""
                continue

            record = ChainStepRecord(
                step_index=i,
                pattern_name=pattern_name,
                task=current_task,
                answer=result.answer,
                iterations=result.iterations,
                ok=result.ok,
                error=result.error,
            )
            chain_steps.append(record)

            # Offset step indices so they don't collide across patterns
            for step in result.steps:
                all_steps.append(
                    Step(
                        index=total_iterations + step.index,
                        thought=step.thought,
                        action=step.action,
                        action_input=step.action_input,
                        observation=step.observation,
                        text=step.text,
                    )
                )
            total_iterations += result.iterations

            if not result.ok and self.stop_on_failure:
                return PatternResult(
                    answer=result.answer,
                    steps=all_steps,
                    iterations=total_iterations,
                    ok=False,
                    error=f"Step {i} ({pattern_name}) failed: {result.error}",
                    metadata={
                        "chain_steps": [_step_to_dict(s) for s in chain_steps],
                        "chain_length": len(self.patterns),
                    },
                )

            # Prepare next task (skip transform for last step)
            if i < len(self.patterns) - 1:
                try:
                    current_task = self.transform_fn(result, i)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("PatternChain: transform_fn raised at step %d: %s", i, exc)
                    current_task = result.answer

        final = chain_steps[-1] if chain_steps else None
        return PatternResult(
            answer=final.answer if final else "",
            steps=all_steps,
            iterations=total_iterations,
            ok=all(s.ok for s in chain_steps),
            metadata={
                "chain_steps": [_step_to_dict(s) for s in chain_steps],
                "chain_length": len(self.patterns),
            },
        )


def _step_to_dict(s: ChainStepRecord) -> dict[str, Any]:
    return {
        "step_index": s.step_index,
        "pattern": s.pattern_name,
        "task": s.task,
        "answer": s.answer,
        "iterations": s.iterations,
        "ok": s.ok,
        "error": s.error,
    }


# ---------------------------------------------------------------------------
# PatternRouter
# ---------------------------------------------------------------------------

RouteFn = Callable[[str], str]


class PatternRouter(BasePattern):
    """Route a task to one of several patterns based on a routing function.

    Args:
        routes: Dict mapping route label → ``BasePattern``.
        route_fn: Callable ``(task: str) -> label`` that returns a key from ``routes``.
        default: Fallback label if ``route_fn`` returns an unknown key.
            If not set and the label is unknown, returns an error result.
    """

    def __init__(
        self,
        routes: dict[str, BasePattern],
        route_fn: RouteFn,
        default: str | None = None,
    ) -> None:
        if not routes:
            raise ValueError("PatternRouter requires at least one route")
        self.routes = routes
        self.route_fn = route_fn
        self.default = default

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Route task to the appropriate pattern and run it.

        Args:
            task: The question or instruction for the agent.

        Returns:
            PatternResult from the selected pattern. ``metadata`` contains:

            - ``route``: the label returned by ``route_fn``
            - ``pattern``: class name of the pattern that ran
            - ``available_routes``: list of all configured route labels
        """
        try:
            label = self.route_fn(task)
        except Exception as exc:  # noqa: BLE001
            logger.warning("PatternRouter: route_fn raised: %s", exc)
            label = self.default or ""

        pattern = self.routes.get(label)
        if pattern is None:
            if self.default is not None:
                logger.debug(
                    "PatternRouter: unknown route %r — falling back to %r", label, self.default
                )
                label = self.default
                pattern = self.routes.get(self.default)

        if pattern is None:
            available = list(self.routes.keys())
            return PatternResult(
                answer="",
                ok=False,
                error=(f"PatternRouter: unknown route {label!r}. Available: {available}"),
                metadata={
                    "route": label,
                    "pattern": None,
                    "available_routes": available,
                },
            )

        logger.debug("PatternRouter: routing %r to %s", label, type(pattern).__name__)
        try:
            result = pattern.run(task, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return PatternResult(
                answer="",
                ok=False,
                error=f"PatternRouter: pattern {type(pattern).__name__} raised: {exc}",
                metadata={
                    "route": label,
                    "pattern": type(pattern).__name__,
                    "available_routes": list(self.routes.keys()),
                },
            )

        # Merge routing metadata into the result
        result.metadata["route"] = label
        result.metadata["pattern"] = type(pattern).__name__
        result.metadata["available_routes"] = list(self.routes.keys())
        return result
