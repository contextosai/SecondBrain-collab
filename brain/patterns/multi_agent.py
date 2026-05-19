"""MultiAgentOrchestrator — parallel sub-agents with consensus synthesis.

Pattern:
  1. Decompose a task into N parallel sub-tasks (or accept a pre-defined list).
  2. Spawn each sub-agent in a thread (using any BasePattern).
  3. Collect results with a timeout.
  4. Synthesize: merge or vote on the results to produce a final answer.

This pattern suits:
- Parallel research across multiple topics
- Ensemble generation (diversity sampling)
- Fact-checking from multiple sources
- Divide-and-conquer over large document sets

Usage::

    from brain.patterns.multi_agent import MultiAgentOrchestrator, SubTask
    from brain.patterns.react import ReActAgent

    def lookup(q: str) -> str:
        return f"[lookup: {q}]"

    tasks = [
        SubTask("researcher", "Find the history of RAG", ReActAgent(tools={"lookup": lookup})),
        SubTask("analyst",    "Explain the trade-offs of RAG vs fine-tuning", ReActAgent()),
        SubTask("writer",     "Write a one-paragraph summary of RAG", ReActAgent()),
    ]
    orch = MultiAgentOrchestrator()
    result = orch.run("Produce a brief guide on Retrieval-Augmented Generation", subtasks=tasks)
    print(result.answer)
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import Any

from brain.providers.base import LLMProvider

from .base import BasePattern, PatternResult, Step

logger = logging.getLogger(__name__)

_DECOMPOSE_SYSTEM = """\
You are an orchestration planner. Break the task into exactly {n} independent sub-tasks.
Return a JSON array of strings (one per sub-task). No explanation outside the JSON.
Example: ["Research X", "Analyse Y", "Summarise Z"]
"""

_SYNTHESIZE_SYSTEM = """\
You are a synthesis agent. Multiple specialist agents have each completed a sub-task.
Combine their outputs into one cohesive, well-structured final answer.
Do not mention the individual agents — just produce the best possible answer.
"""


@dataclass
class SubTask:
    """One unit of work for a sub-agent."""

    name: str
    task: str
    pattern: BasePattern  # any BasePattern subclass


@dataclass
class SubTaskResult:
    name: str
    task: str
    result: PatternResult
    error: str | None = None


class MultiAgentOrchestrator(BasePattern):
    """Run sub-agents in parallel and synthesize their outputs.

    Args:
        provider: LLMProvider for decomposition + synthesis steps.
        max_workers: thread-pool size (default: number of sub-tasks, capped at 8).
        timeout_s: per-agent timeout in seconds.
        n_decompose: if subtasks are not provided to run(), auto-decompose into this many.
    """

    def __init__(
        self,
        provider: LLMProvider | None = None,
        max_workers: int = 8,
        timeout_s: float = 60.0,
        n_decompose: int = 3,
    ) -> None:
        self.max_workers = max_workers
        self.timeout_s = timeout_s
        self.n_decompose = n_decompose
        self._provider = provider

    def _get_provider(self) -> LLMProvider:
        if self._provider is not None:
            return self._provider
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()

    def _auto_decompose(self, task: str, provider: LLMProvider) -> list[str]:
        import json
        import re

        result = provider.generate(
            messages=[
                {
                    "role": "system",
                    "content": _DECOMPOSE_SYSTEM.format(n=self.n_decompose),
                    "cache_stable": True,
                },
                {"role": "user", "content": task},
            ],
            tools=[],
            tool_choice="none",
        )
        text = result.text.strip()
        match = re.search(r"\[.*?\]", text, re.DOTALL)
        if match:
            try:
                plan = json.loads(match.group())
                if isinstance(plan, list):
                    return [str(s) for s in plan][: self.n_decompose]
            except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
        # Fallback: split on newlines
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return lines[: self.n_decompose] or [task]

    def _synthesize(
        self, task: str, sub_results: list[SubTaskResult], provider: LLMProvider
    ) -> str:
        parts = []
        for sr in sub_results:
            if sr.error:
                parts.append(f"[{sr.name}] ERROR: {sr.error}")
            else:
                parts.append(f"[{sr.name}] {sr.result.answer}")
        combined = "\n\n".join(parts)
        try:
            result = provider.generate(
                messages=[
                    {"role": "system", "content": _SYNTHESIZE_SYSTEM, "cache_stable": True},
                    {
                        "role": "user",
                        "content": f"Original task: {task}\n\nSub-agent outputs:\n{combined}",
                    },
                ],
                tools=[],
                tool_choice="none",
            )
            return result.text.strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("MultiAgentOrchestrator: synthesis failed: %s", exc)
            return combined

    def run(self, task: str, subtasks: list[SubTask] | None = None, **kwargs: Any) -> PatternResult:
        provider = self._get_provider()

        # Build subtasks if not provided
        if not subtasks:
            sub_task_descriptions = self._auto_decompose(task, provider)
            from .react import ReActAgent

            subtasks = [
                SubTask(name=f"agent_{i}", task=desc, pattern=ReActAgent(provider=self._provider))
                for i, desc in enumerate(sub_task_descriptions)
            ]

        workers = min(self.max_workers, len(subtasks))
        sub_results: list[SubTaskResult] = []
        steps: list[Step] = []

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(st.pattern.run, st.task): st for st in subtasks}
            for future in as_completed(futures, timeout=self.timeout_s + 1):
                st = futures[future]
                try:
                    pat_result = future.result(timeout=self.timeout_s)
                    sr = SubTaskResult(name=st.name, task=st.task, result=pat_result)
                except FuturesTimeout:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    sr = SubTaskResult(
                        name=st.name,
                        task=st.task,
                        result=PatternResult(answer="", ok=False, error="timeout"),
                        error="timeout",
                    )
                except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                    sr = SubTaskResult(
                        name=st.name,
                        task=st.task,
                        result=PatternResult(answer="", ok=False, error=str(exc)),
                        error=str(exc),
                    )
                sub_results.append(sr)
                steps.append(
                    Step(
                        index=len(steps),
                        action=st.name,
                        action_input=st.task,
                        observation=sr.result.answer if not sr.error else f"ERROR: {sr.error}",
                    )
                )

        answer = self._synthesize(task, sub_results, provider)
        ok = any(not sr.error for sr in sub_results)

        return PatternResult(
            answer=answer,
            steps=steps,
            iterations=len(subtasks),
            ok=ok,
            metadata={
                "sub_results": [
                    {"name": sr.name, "ok": not sr.error, "answer": sr.result.answer}
                    for sr in sub_results
                ]
            },
        )
