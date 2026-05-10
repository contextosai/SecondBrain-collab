"""Human-in-the-Loop (HITL) agent pattern.

Wraps any ``BasePattern`` with configurable approval gates so a human (or
automated policy) can review and approve/reject each step before execution.

This is critical for safe agentic systems: the agent plans its next action,
the reviewer decides whether to allow it, and execution only proceeds with
explicit approval.

Usage::

    from brain.patterns.human_in_loop import HITLAgent, HITLResult, Verdict

    def my_reviewer(step: HITLStep) -> Verdict:
        print(f"Agent wants to call: {step.action}({step.action_input})")
        answer = input("Allow? [y/n/edit]: ").strip().lower()
        if answer == "y":
            return Verdict.APPROVE
        elif answer.startswith("edit:"):
            return Verdict(approved=True, override_input=answer[5:].strip())
        return Verdict.REJECT

    agent = HITLAgent(
        tools={"search": my_search_fn},
        review_fn=my_reviewer,
    )
    result = agent.run("Research the latest AI safety papers")
    print(result.answer)
    print(f"Approved: {result.approved_steps}, Rejected: {result.rejected_steps}")

Automated review (for CI / policy enforcement)::

    from brain.patterns.human_in_loop import HITLAgent, Verdict, allow_all, block_all

    # Allow everything (useful for testing)
    agent = HITLAgent(tools={...}, review_fn=allow_all)

    # Block specific tool names
    def no_write_tools(step):
        if step.action in ("write_file", "delete_record"):
            return Verdict.REJECT
        return Verdict.APPROVE

    agent = HITLAgent(tools={...}, review_fn=no_write_tools)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from brain.providers.base import LLMProvider

from .base import BasePattern, PatternResult, Step, Tool
from .react import _SYSTEM_PROMPT, _parse

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Verdict — the reviewer's decision
# ---------------------------------------------------------------------------


class VerdictKind(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    EDIT = "edit"  # approve but override the action_input


@dataclass
class Verdict:
    """A reviewer's decision on a proposed agent step.

    Attributes:
        approved: Whether the step is allowed to proceed.
        override_input: If set, replace the agent's ``action_input`` with this
            string before calling the tool. Implies ``approved=True``.
        reason: Optional human-readable explanation for the decision.
    """

    approved: bool
    override_input: str | None = None
    reason: str = ""

    @classmethod
    @property
    def APPROVE(cls) -> "Verdict":  # noqa: N802
        return Verdict(approved=True)

    @classmethod
    @property
    def REJECT(cls) -> "Verdict":  # noqa: N802
        return Verdict(approved=False)


# ---------------------------------------------------------------------------
# HITLStep — what the reviewer sees
# ---------------------------------------------------------------------------


@dataclass
class HITLStep:
    """A proposed step surfaced to the human reviewer.

    Attributes:
        step_index: Which iteration this is (0-based).
        thought: The agent's reasoning text.
        action: The tool name the agent wants to call.
        action_input: The argument the agent wants to pass.
        conversation_so_far: The full message history up to this point.
    """

    step_index: int
    thought: str
    action: str
    action_input: str
    conversation_so_far: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# HITLResult — extended PatternResult
# ---------------------------------------------------------------------------


@dataclass
class HITLResult(PatternResult):
    """PatternResult extended with HITL-specific metrics.

    Attributes:
        approved_steps: Number of steps the reviewer approved.
        rejected_steps: Number of steps the reviewer rejected.
        rejection_reasons: List of (step_index, reason) tuples for rejections.
        stopped_by_reviewer: True if the run stopped because of a rejection.
    """

    approved_steps: int = 0
    rejected_steps: int = 0
    rejection_reasons: list[tuple[int, str]] = field(default_factory=list)
    stopped_by_reviewer: bool = False


# ---------------------------------------------------------------------------
# Built-in reviewer policies
# ---------------------------------------------------------------------------

ReviewFn = Callable[[HITLStep], Verdict]


def allow_all(step: HITLStep) -> Verdict:
    """Reviewer that approves every step. Useful for testing."""
    return Verdict(approved=True)


def block_all(step: HITLStep) -> Verdict:
    """Reviewer that rejects every step. Useful for testing rejection paths."""
    return Verdict(approved=False, reason="block_all policy")


def block_tools(*tool_names: str) -> ReviewFn:
    """Return a reviewer that rejects specific tool names and approves the rest.

    Args:
        *tool_names: Tool names to block.

    Returns:
        A ReviewFn callable.
    """
    blocked = frozenset(tool_names)

    def _reviewer(step: HITLStep) -> Verdict:
        if step.action in blocked:
            return Verdict(approved=False, reason=f"tool '{step.action}' is blocked")
        return Verdict(approved=True)

    return _reviewer


# ---------------------------------------------------------------------------
# HITLAgent
# ---------------------------------------------------------------------------


class HITLAgent(BasePattern):
    """ReAct agent with human-in-the-loop approval gates.

    Before every tool call the agent proposes, ``review_fn`` is called with a
    ``HITLStep`` describing the proposed action. If the reviewer returns
    ``Verdict(approved=False)``, the step is skipped, the agent is told the
    action was rejected, and the loop continues.

    If ``stop_on_rejection=True`` (default: False), the first rejection
    terminates the run immediately.

    Args:
        tools: Mapping of tool name → callable(str) -> str.
        review_fn: Callable that receives a ``HITLStep`` and returns a ``Verdict``.
            Defaults to ``allow_all`` (no-op gate — useful for testing).
        provider: LLMProvider instance; if None, uses LocalEchoProvider.
        max_steps: Maximum iterations before giving up.
        stop_on_rejection: If True, the first rejection ends the run.
        system_prompt: Override the default ReAct system prompt.
    """

    def __init__(
        self,
        tools: dict[str, Tool] | None = None,
        review_fn: ReviewFn | None = None,
        provider: LLMProvider | None = None,
        max_steps: int = 8,
        stop_on_rejection: bool = False,
        system_prompt: str | None = None,
    ) -> None:
        self.tools: dict[str, Tool] = tools or {}
        self.review_fn: ReviewFn = review_fn or allow_all
        self.max_steps = max_steps
        self.stop_on_rejection = stop_on_rejection
        self._system_prompt = system_prompt
        self._provider = provider

    def _get_provider(self) -> LLMProvider:
        if self._provider is not None:
            return self._provider
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()

    def run(self, task: str, **kwargs: Any) -> HITLResult:  # type: ignore[override]
        """Run the HITL agent.

        Args:
            task: The question or instruction for the agent.

        Returns:
            HITLResult (extends PatternResult) with approval/rejection counts.
        """
        provider = self._get_provider()
        tool_names = ", ".join(self.tools.keys()) if self.tools else "none"
        system = (self._system_prompt or _SYSTEM_PROMPT).format(tool_names=tool_names)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": task},
        ]
        steps: list[Step] = []
        approved_count = 0
        rejected_count = 0
        rejection_reasons: list[tuple[int, str]] = []

        for i in range(self.max_steps):
            try:
                llm_result = provider.generate(messages, tools=[], tool_choice="none")
            except Exception as exc:  # noqa: BLE001
                logger.warning("HITLAgent: provider error at step %d: %s", i, exc)
                return HITLResult(
                    answer="",
                    steps=steps,
                    iterations=i,
                    ok=False,
                    error=str(exc),
                    approved_steps=approved_count,
                    rejected_steps=rejected_count,
                    rejection_reasons=rejection_reasons,
                )

            text = llm_result.text.strip()
            thought, action, action_input, final = _parse(text)

            if final is not None:
                steps.append(Step(index=i, thought=thought, text=text))
                return HITLResult(
                    answer=final,
                    steps=steps,
                    iterations=i + 1,
                    approved_steps=approved_count,
                    rejected_steps=rejected_count,
                    rejection_reasons=rejection_reasons,
                )

            # No action — treat as final answer
            if not action:
                steps.append(Step(index=i, thought=thought, text=text))
                return HITLResult(
                    answer=text,
                    steps=steps,
                    iterations=i + 1,
                    approved_steps=approved_count,
                    rejected_steps=rejected_count,
                    rejection_reasons=rejection_reasons,
                )

            # Present the proposed step to the reviewer
            hitl_step = HITLStep(
                step_index=i,
                thought=thought,
                action=action,
                action_input=action_input,
                conversation_so_far=list(messages),
            )

            try:
                verdict = self.review_fn(hitl_step)
            except Exception as exc:  # noqa: BLE001
                logger.warning("HITLAgent: review_fn raised at step %d: %s", i, exc)
                verdict = Verdict(approved=False, reason=f"review_fn error: {exc}")

            if not verdict.approved:
                rejected_count += 1
                rejection_reasons.append((i, verdict.reason))
                logger.info("HITLAgent: step %d rejected: %s", i, verdict.reason)

                if self.stop_on_rejection:
                    steps.append(
                        Step(
                            index=i,
                            thought=thought,
                            action=action,
                            action_input=action_input,
                            text=text,
                        )
                    )
                    return HITLResult(
                        answer="",
                        steps=steps,
                        iterations=i + 1,
                        ok=False,
                        error=f"Step {i} rejected by reviewer: {verdict.reason}",
                        approved_steps=approved_count,
                        rejected_steps=rejected_count,
                        rejection_reasons=rejection_reasons,
                        stopped_by_reviewer=True,
                    )

                # Tell the agent the action was rejected and continue
                rejection_msg = (
                    f"Action '{action}' was rejected by the safety reviewer"
                    + (f": {verdict.reason}" if verdict.reason else "")
                    + ". Please try a different approach."
                )
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": f"Observation: {rejection_msg}"})
                steps.append(
                    Step(
                        index=i,
                        thought=thought,
                        action=action,
                        action_input=action_input,
                        observation=rejection_msg,
                        text=text,
                    )
                )
                continue

            # Approved — optionally override the input
            approved_count += 1
            effective_input = (
                verdict.override_input if verdict.override_input is not None else action_input
            )

            if action in self.tools:
                try:
                    observation = str(self.tools[action](effective_input))
                except Exception as exc:  # noqa: BLE001
                    observation = f"Tool error: {exc}"
            else:
                observation = f"Unknown tool '{action}'. Available: {tool_names}"

            step = Step(
                index=i,
                thought=thought,
                action=action,
                action_input=effective_input,
                observation=observation,
                text=text,
            )
            steps.append(step)

            messages.append({"role": "assistant", "content": text})
            messages.append({"role": "user", "content": f"Observation: {observation}"})

        return HITLResult(
            answer=steps[-1].text if steps else "",
            steps=steps,
            iterations=self.max_steps,
            ok=False,
            error="max_steps reached without Final Answer",
            approved_steps=approved_count,
            rejected_steps=rejected_count,
            rejection_reasons=rejection_reasons,
        )
