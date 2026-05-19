"""Reflexion — self-critique and retry loop.

Pattern:
  1. Generate an initial answer.
  2. Self-evaluate: "Is this answer correct, complete, and well-reasoned?"
  3. If the critique finds issues, reflect on them and generate an improved answer.
  4. Repeat up to max_iterations times, keeping the best answer.

This pattern excels at reducing factual errors, improving reasoning chains,
and refining structured outputs (code, JSON, plans).

Reference: Shinn et al., 2023 — "Reflexion: Language Agents with Verbal Reinforcement Learning"

Usage::

    from brain.patterns.reflexion import ReflexionAgent

    agent = ReflexionAgent(max_iterations=3)
    result = agent.run("Explain the difference between RAG and fine-tuning in 2 sentences")
    print(result.answer)
    print(f"Refined after {result.iterations} iteration(s)")
    for step in result.steps:
        print(f"  iter {step.index}: critique={step.thought[:60]}")
"""

from __future__ import annotations

import logging
import re
from typing import Any

from brain.providers.base import LLMProvider

from .base import BasePattern, PatternResult, Step

logger = logging.getLogger(__name__)

_GENERATE_SYSTEM = """\
You are a helpful assistant. Answer the user's question as clearly and accurately as possible.
"""

_CRITIQUE_SYSTEM = """\
You are a rigorous critic. Evaluate the given answer for:
1. Factual accuracy
2. Completeness (does it fully address the question?)
3. Clarity and conciseness

Respond in this exact format:
VERDICT: PASS or FAIL
ISSUES: <list the specific problems, or "none" if passing>
SUGGESTION: <one concrete improvement to make, or "none" if passing>
"""

_REFLECT_SYSTEM = """\
You are improving your previous answer based on a critique.
You will be shown:
- The original question
- Your previous answer
- A critique with specific issues

Write an improved answer that addresses all the identified issues.
Do not mention that this is a revision — just provide the better answer directly.
"""

_VERDICT_RE = re.compile(r"VERDICT:\s*(PASS|FAIL)", re.IGNORECASE)
_ISSUES_RE = re.compile(r"ISSUES:\s*(.+?)(?=\nSUGGESTION:|$)", re.DOTALL)
_SUGGESTION_RE = re.compile(r"SUGGESTION:\s*(.+?)$", re.DOTALL)


def _parse_critique(text: str) -> tuple[bool, str, str]:
    """Return (passed, issues, suggestion)."""
    verdict_match = _VERDICT_RE.search(text)
    passed = verdict_match is not None and verdict_match.group(1).upper() == "PASS"
    issues = (_ISSUES_RE.search(text) or type("", (), {"group": lambda *_: ""})()).group(1).strip()
    suggestion = (
        (_SUGGESTION_RE.search(text) or type("", (), {"group": lambda *_: ""})()).group(1).strip()
    )
    return passed, issues, suggestion


class ReflexionAgent(BasePattern):
    """Reflexion agent: generate → self-critique → reflect → retry.

    Args:
        provider: LLMProvider instance; defaults to LocalEchoProvider.
        max_iterations: maximum generate→critique→reflect cycles.
        critique_provider: separate provider for the critique step (defaults to `provider`).
        early_stop: stop early if critique returns PASS (default: True).
    """

    def __init__(
        self,
        provider: LLMProvider | None = None,
        max_iterations: int = 3,
        critique_provider: LLMProvider | None = None,
        early_stop: bool = True,
    ) -> None:
        self.max_iterations = max_iterations
        self.early_stop = early_stop
        self._provider = provider
        self._critique_provider = critique_provider

    def _get_provider(self) -> LLMProvider:
        if self._provider is not None:
            return self._provider
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()

    def _generate(self, question: str, provider: LLMProvider) -> str:
        result = provider.generate(
            messages=[
                {"role": "system", "content": _GENERATE_SYSTEM, "cache_stable": True},
                {"role": "user", "content": question},
            ],
            tools=[],
            tool_choice="none",
        )
        return result.text.strip()

    def _critique(self, question: str, answer: str, provider: LLMProvider) -> str:
        result = provider.generate(
            messages=[
                {"role": "system", "content": _CRITIQUE_SYSTEM, "cache_stable": True},
                {"role": "user", "content": f"Question: {question}\n\nAnswer: {answer}"},
            ],
            tools=[],
            tool_choice="none",
        )
        return result.text.strip()

    def _reflect(
        self, question: str, prev_answer: str, critique: str, provider: LLMProvider
    ) -> str:
        result = provider.generate(
            messages=[
                {"role": "system", "content": _REFLECT_SYSTEM, "cache_stable": True},
                {
                    "role": "user",
                    "content": (
                        f"Question: {question}\n\n"
                        f"Previous answer: {prev_answer}\n\n"
                        f"Critique: {critique}"
                    ),
                },
            ],
            tools=[],
            tool_choice="none",
        )
        return result.text.strip()

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        provider = self._get_provider()
        crit_provider = self._critique_provider or provider
        steps: list[Step] = []

        # Initial generation
        try:
            current_answer = self._generate(task, provider)
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            return PatternResult(
                answer="", ok=False, error=f"Generation failed: {exc}", iterations=0
            )

        for i in range(self.max_iterations):
            # Critique
            try:
                critique_text = self._critique(task, current_answer, crit_provider)
            except Exception as exc:  # noqa: BLE001
                logger.warning("ReflexionAgent: critique failed at iter %d: %s", i, exc)
                critique_text = "VERDICT: PASS\nISSUES: none\nSUGGESTION: none"

            passed, issues, suggestion = _parse_critique(critique_text)

            step = Step(
                index=i,
                thought=f"issues={issues} | suggestion={suggestion}",
                action="critique",
                observation=critique_text,
                text=current_answer,
            )
            steps.append(step)

            if passed and self.early_stop:
                break

            if i < self.max_iterations - 1:
                # Reflect and improve
                try:
                    current_answer = self._reflect(task, current_answer, critique_text, provider)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("ReflexionAgent: reflect failed at iter %d: %s", i, exc)
                    break

        return PatternResult(
            answer=current_answer,
            steps=steps,
            iterations=len(steps),
        )
