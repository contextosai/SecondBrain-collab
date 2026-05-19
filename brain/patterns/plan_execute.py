"""Plan-and-Execute — separate planning from execution.

Pattern:
  Phase 1 (Plan):   LLM generates a numbered list of sub-tasks as JSON.
  Phase 2 (Execute): each step is executed sequentially; results feed forward.
  Phase 3 (Synthesize): LLM synthesizes all step results into a final answer.

This pattern suits tasks that benefit from upfront decomposition: research,
multi-file coding, or any workflow with clear sequential dependencies.

Reference: Wang et al., 2023 — "Plan-and-Solve Prompting"

Usage::

    from brain.patterns.plan_execute import PlanAndExecuteAgent

    def web_search(query: str) -> str:
        return f"[result for: {query}]"

    agent = PlanAndExecuteAgent(tools={"web_search": web_search})
    result = agent.run("Research the history and impact of the printing press")
    print(result.answer)
    for step in result.steps:
        print(f"  [{step.index}] {step.action}: {step.observation[:80]}")
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from brain.providers.base import LLMProvider

from .base import BasePattern, PatternResult, Step, Tool

logger = logging.getLogger(__name__)

_PLAN_SYSTEM = """\
You are a planning agent. Break the given task into a numbered list of concrete sub-tasks.
Return ONLY a JSON array of strings, e.g.:
["Search for X", "Summarize findings", "Write conclusion"]
Do not add any explanation outside the JSON array.
"""

_EXEC_SYSTEM = """\
You are an execution agent. You are performing one step of a larger task.
Previous steps and their results are provided as context.
Execute the current step and return a concise result. Be specific and factual.
"""

_SYNTH_SYSTEM = """\
You are a synthesis agent. Given a task and the results of each execution step,
write a clear, complete final answer. Integrate all relevant information.
"""

_JSON_RE = re.compile(r"\[.*?\]", re.DOTALL)


def _parse_plan(text: str) -> list[str]:
    match = _JSON_RE.search(text)
    if match:
        try:
            plan = json.loads(match.group())
            if isinstance(plan, list):
                return [str(s) for s in plan]
        except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
    # Fallback: numbered lines
    steps = []
    for line in text.splitlines():
        line = line.strip()
        if re.match(r"^\d+[\.\)]\s+", line):
            steps.append(re.sub(r"^\d+[\.\)]\s+", "", line))
    return steps or [text.strip()]


class PlanAndExecuteAgent(BasePattern):
    """Plan-and-Execute agent: plan first, then execute step by step.

    Args:
        tools: mapping of tool name → callable(str) -> str.
            If provided, the executor first tries to match the step to a tool name;
            otherwise it calls the LLM to execute each step.
        provider: LLMProvider instance; defaults to LocalEchoProvider.
        max_plan_steps: cap on number of plan steps (prevents runaway plans).
        replan_on_failure: if a step fails, ask the LLM to replan from that point.
    """

    def __init__(
        self,
        tools: dict[str, Tool] | None = None,
        provider: LLMProvider | None = None,
        max_plan_steps: int = 10,
        replan_on_failure: bool = False,
    ) -> None:
        self.tools: dict[str, Tool] = tools or {}
        self.max_plan_steps = max_plan_steps
        self.replan_on_failure = replan_on_failure
        self._provider = provider

    def _get_provider(self) -> LLMProvider:
        if self._provider is not None:
            return self._provider
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()

    def _plan(self, task: str, provider: LLMProvider) -> list[str]:
        result = provider.generate(
            messages=[
                {"role": "system", "content": _PLAN_SYSTEM, "cache_stable": True},
                {"role": "user", "content": task},
            ],
            tools=[],
            tool_choice="none",
        )
        return _parse_plan(result.text)[: self.max_plan_steps]

    def _execute_step(
        self,
        step_desc: str,
        context: str,
        provider: LLMProvider,
    ) -> str:
        # Try to match a tool by keyword in step description
        for tool_name, tool_fn in self.tools.items():
            if tool_name.lower() in step_desc.lower():
                try:
                    return tool_fn(step_desc)
                except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                    return f"Tool error: {exc}"

        # Fall back to LLM execution
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _EXEC_SYSTEM, "cache_stable": True},
        ]
        if context:
            messages.append({"role": "user", "content": f"Context so far:\n{context}"})
        messages.append({"role": "user", "content": f"Current step: {step_desc}"})

        try:
            result = provider.generate(messages, tools=[], tool_choice="none")
            return result.text.strip()
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            return f"Execution error: {exc}"

    def _synthesize(self, task: str, steps: list[Step], provider: LLMProvider) -> str:
        step_summary = "\n".join(f"Step {s.index + 1} ({s.action}): {s.observation}" for s in steps)
        try:
            result = provider.generate(
                messages=[
                    {"role": "system", "content": _SYNTH_SYSTEM, "cache_stable": True},
                    {"role": "user", "content": f"Task: {task}\n\nStep results:\n{step_summary}"},
                ],
                tools=[],
                tool_choice="none",
            )
            return result.text.strip()
        except Exception as exc:  # noqa: BLE001
            # Fallback: concatenate observations
            logger.warning("PlanAndExecuteAgent: synthesis failed: %s", exc)
            return step_summary

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        provider = self._get_provider()

        # Phase 1: Plan
        try:
            plan = self._plan(task, provider)
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            return PatternResult(answer="", ok=False, error=f"Planning failed: {exc}")

        if not plan:
            return PatternResult(answer="", ok=False, error="Empty plan generated")

        # Phase 2: Execute
        steps: list[Step] = []
        context_parts: list[str] = []

        for i, step_desc in enumerate(plan):
            context = "\n".join(context_parts)
            observation = self._execute_step(step_desc, context, provider)
            step = Step(
                index=i,
                action=step_desc,
                observation=observation,
            )
            steps.append(step)
            context_parts.append(f"Step {i + 1}: {step_desc} → {observation}")

        # Phase 3: Synthesize
        answer = self._synthesize(task, steps, provider)

        return PatternResult(
            answer=answer,
            steps=steps,
            iterations=len(steps),
        )
