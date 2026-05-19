"""ReAct — Reasoning + Acting in alternating steps.

Pattern loop:
  1. Prompt LLM with task + available tools → get Thought / Action / Action Input
  2. Execute the named tool with the input
  3. Feed Observation back into the conversation
  4. Repeat until "Final Answer:" appears or max_steps is reached

Reference: Yao et al., 2022 — "ReAct: Synergizing Reasoning and Acting in Language Models"

Usage::

    from brain.patterns.react import ReActAgent
    from brain.patterns.base import Tool

    def search(query: str) -> str:
        return f"Search results for: {query}"

    agent = ReActAgent(tools={"search": search})
    result = agent.run("What is the capital of France?")
    print(result.answer)
    print(result.steps)         # list of Step objects
"""

from __future__ import annotations

import logging
import re
from typing import Any

from brain.providers.base import LLMProvider

from .base import BasePattern, PatternResult, Step, Tool

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """\
You are a ReAct agent. Solve the task by alternating Thought/Action/Action Input/Observation steps.

Available tools: {tool_names}

Rules:
- Always start with "Thought:" to reason about what to do next.
- Then "Action:" (one of the available tool names).
- Then "Action Input:" (the string to pass to the tool).
- After each Observation, continue with another Thought.
- When you have a final answer, write "Final Answer:" followed by the answer.

Example format:
Thought: I need to look up the capital.
Action: search
Action Input: capital of France
Observation: Paris is the capital of France.
Thought: I now know the answer.
Final Answer: Paris
"""

_FINAL_RE = re.compile(r"Final Answer:\s*(.+)", re.IGNORECASE | re.DOTALL)
_THOUGHT_RE = re.compile(r"Thought:\s*(.+?)(?=\nAction:|$)", re.DOTALL)
_ACTION_RE = re.compile(r"Action:\s*(.+?)(?=\n|$)")
_INPUT_RE = re.compile(r"Action Input:\s*(.+?)(?=\n|$)", re.DOTALL)


def _parse(text: str) -> tuple[str, str, str, str | None]:
    """Return (thought, action, action_input, final_answer_or_None)."""
    final = _FINAL_RE.search(text)
    if final:
        return "", "", "", final.group(1).strip()
    thought = (_THOUGHT_RE.search(text) or type("", (), {"group": lambda *_: ""})()).group(1)
    action = (_ACTION_RE.search(text) or type("", (), {"group": lambda *_: ""})()).group(1)
    action_input = (_INPUT_RE.search(text) or type("", (), {"group": lambda *_: ""})()).group(1)
    return (
        (thought or "").strip(),
        (action or "").strip(),
        (action_input or "").strip(),
        None,
    )


class ReActAgent(BasePattern):
    """ReAct agent: reason and act in alternating steps.

    Args:
        tools: mapping of tool name → callable(str) -> str.
        provider: LLMProvider instance; if None, uses LocalEchoProvider (offline-safe).
        max_steps: maximum Thought/Action/Observation cycles before giving up.
        system_prompt: override the default ReAct system prompt.
    """

    def __init__(
        self,
        tools: dict[str, Tool] | None = None,
        provider: LLMProvider | None = None,
        max_steps: int = 8,
        system_prompt: str | None = None,
    ) -> None:
        self.tools: dict[str, Tool] = tools or {}
        self.max_steps = max_steps
        self._system_prompt = system_prompt
        self._provider = provider

    def _get_provider(self) -> LLMProvider:
        if self._provider is not None:
            return self._provider
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        provider = self._get_provider()
        tool_names = ", ".join(self.tools.keys()) if self.tools else "none"
        system = (self._system_prompt or _SYSTEM_PROMPT).format(tool_names=tool_names)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system, "cache_stable": True},
            {"role": "user", "content": task},
        ]
        steps: list[Step] = []

        for i in range(self.max_steps):
            try:
                result = provider.generate(messages, tools=[], tool_choice="none")
            except Exception as exc:  # noqa: BLE001
                logger.warning("ReActAgent: provider error at step %d: %s", i, exc)
                return PatternResult(
                    answer="",
                    steps=steps,
                    iterations=i,
                    ok=False,
                    error=str(exc),
                )

            text = result.text.strip()
            thought, action, action_input, final = _parse(text)

            step = Step(
                index=i,
                thought=thought,
                action=action,
                action_input=action_input,
                text=text,
            )

            if final is not None:
                step.observation = ""
                steps.append(step)
                return PatternResult(answer=final, steps=steps, iterations=i + 1)

            # Execute tool
            observation: str
            if action and action in self.tools:
                try:
                    observation = str(self.tools[action](action_input))
                except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                    observation = f"Tool error: {exc}"
            elif action:
                observation = f"Unknown tool '{action}'. Available: {tool_names}"
            else:
                # LLM gave a plain response — treat as final answer
                step.observation = ""
                steps.append(step)
                return PatternResult(answer=text, steps=steps, iterations=i + 1)

            step.observation = observation
            steps.append(step)

            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": f"Observation: {observation}"})

        return PatternResult(
            answer=steps[-1].text if steps else "",
            steps=steps,
            iterations=self.max_steps,
            ok=False,
            error="max_steps reached without Final Answer",
        )
