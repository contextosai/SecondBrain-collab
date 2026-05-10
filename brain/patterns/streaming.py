"""Streaming ReAct agent — yields PatternEvent objects as the agent thinks and acts.

Unlike ``ReActAgent.run()`` which blocks until a final answer, ``StreamingReActAgent``
exposes a generator interface so callers can react to each step in real time:

    from brain.patterns.streaming import StreamingReActAgent, EventKind

    agent = StreamingReActAgent(tools={"search": my_search})

    for event in agent.stream("What is the capital of France?"):
        if event.kind == EventKind.THOUGHT:
            print(f"[thinking] {event.text}")
        elif event.kind == EventKind.ACTION:
            print(f"[calling]  {event.action}({event.action_input})")
        elif event.kind == EventKind.OBSERVATION:
            print(f"[result]   {event.text}")
        elif event.kind == EventKind.FINAL:
            print(f"[answer]   {event.text}")

The generator also yields an ``EventKind.ERROR`` event (and then stops) if the
provider raises or max_steps is exceeded.

Use ``agent.run()`` for the standard blocking interface that returns
``PatternResult`` — it internally calls ``stream()`` and aggregates.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterator

from brain.providers.base import LLMProvider

from .base import BasePattern, PatternResult, Step, Tool
from .react import _SYSTEM_PROMPT, _parse

logger = logging.getLogger(__name__)


class EventKind(str, Enum):
    """Type tags for streaming events emitted by StreamingReActAgent."""

    THOUGHT = "thought"
    ACTION = "action"
    OBSERVATION = "observation"
    FINAL = "final"
    ERROR = "error"
    STEP_START = "step_start"  # emitted at the beginning of each iteration


@dataclass
class PatternEvent:
    """A single streaming event from StreamingReActAgent.

    Attributes:
        kind: What kind of event this is (see ``EventKind``).
        text: The text payload (thought, observation, answer, error message).
        action: Tool name (only set for ``ACTION`` events).
        action_input: Tool argument (only set for ``ACTION`` events).
        step_index: Which agent iteration this event belongs to (0-based).
        metadata: Arbitrary extra data attached to the event.
    """

    kind: EventKind
    text: str = ""
    action: str = ""
    action_input: str = ""
    step_index: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    # Convenience predicates
    @property
    def is_final(self) -> bool:
        return self.kind == EventKind.FINAL

    @property
    def is_error(self) -> bool:
        return self.kind == EventKind.ERROR


class StreamingReActAgent(BasePattern):
    """ReAct agent with a streaming generator interface.

    Emits ``PatternEvent`` objects for each reasoning step so UIs and
    pipelines can react in real time rather than waiting for the full answer.

    Args:
        tools: Mapping of tool name → callable(str) -> str.
        provider: LLMProvider instance; if None, uses LocalEchoProvider (offline-safe).
        max_steps: Maximum Thought/Action/Observation cycles before giving up.
        system_prompt: Override the default ReAct system prompt.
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

    def stream(self, task: str, **kwargs: Any) -> Iterator[PatternEvent]:
        """Run the agent and yield PatternEvent objects for each step.

        The generator always ends with either an ``EventKind.FINAL`` or an
        ``EventKind.ERROR`` event. Callers can use ``next()``, ``for`` loops,
        or collect via ``list(agent.stream(task))``.

        Args:
            task: The question or instruction for the agent.
            **kwargs: Ignored; present for interface compatibility.

        Yields:
            PatternEvent — one per thought, action, observation, and final answer.
        """
        provider = self._get_provider()
        tool_names = ", ".join(self.tools.keys()) if self.tools else "none"
        system = (self._system_prompt or _SYSTEM_PROMPT).format(tool_names=tool_names)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": task},
        ]

        for i in range(self.max_steps):
            yield PatternEvent(kind=EventKind.STEP_START, step_index=i)

            try:
                result = provider.generate(messages, tools=[], tool_choice="none")
            except Exception as exc:  # noqa: BLE001
                logger.warning("StreamingReActAgent: provider error at step %d: %s", i, exc)
                yield PatternEvent(kind=EventKind.ERROR, text=str(exc), step_index=i)
                return

            text = result.text.strip()
            thought, action, action_input, final = _parse(text)

            if final is not None:
                yield PatternEvent(kind=EventKind.THOUGHT, text=thought, step_index=i)
                yield PatternEvent(kind=EventKind.FINAL, text=final, step_index=i)
                return

            if thought:
                yield PatternEvent(kind=EventKind.THOUGHT, text=thought, step_index=i)

            if action and action in self.tools:
                yield PatternEvent(
                    kind=EventKind.ACTION,
                    action=action,
                    action_input=action_input,
                    step_index=i,
                )
                try:
                    observation = str(self.tools[action](action_input))
                except Exception as exc:  # noqa: BLE001
                    observation = f"Tool error: {exc}"
                yield PatternEvent(kind=EventKind.OBSERVATION, text=observation, step_index=i)
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": f"Observation: {observation}"})

            elif action:
                # Unknown tool
                observation = f"Unknown tool '{action}'. Available: {tool_names}"
                yield PatternEvent(
                    kind=EventKind.ACTION,
                    action=action,
                    action_input=action_input,
                    step_index=i,
                )
                yield PatternEvent(kind=EventKind.OBSERVATION, text=observation, step_index=i)
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": f"Observation: {observation}"})

            else:
                # Plain response — treat as final
                yield PatternEvent(kind=EventKind.FINAL, text=text, step_index=i)
                return

        yield PatternEvent(
            kind=EventKind.ERROR,
            text="max_steps reached without Final Answer",
            step_index=self.max_steps - 1,
        )

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        """Blocking interface — collects all streaming events into a PatternResult.

        Equivalent to ``ReActAgent.run()`` but internally uses the generator
        so the same logic is exercised in both streaming and blocking modes.

        Args:
            task: The question or instruction for the agent.

        Returns:
            PatternResult with answer, steps, iterations, ok, error, metadata.
        """
        steps: list[Step] = []
        current: dict[str, Any] = {}
        final_answer = ""
        error: str | None = None
        iterations = 0

        for event in self.stream(task, **kwargs):
            if event.kind == EventKind.STEP_START:
                current = {
                    "index": event.step_index,
                    "thought": "",
                    "action": "",
                    "action_input": "",
                    "observation": "",
                    "text": "",
                }
                iterations = event.step_index + 1

            elif event.kind == EventKind.THOUGHT:
                current["thought"] = event.text

            elif event.kind == EventKind.ACTION:
                current["action"] = event.action
                current["action_input"] = event.action_input

            elif event.kind == EventKind.OBSERVATION:
                current["observation"] = event.text
                steps.append(
                    Step(
                        index=current.get("index", len(steps)),
                        thought=current.get("thought", ""),
                        action=current.get("action", ""),
                        action_input=current.get("action_input", ""),
                        observation=event.text,
                    )
                )

            elif event.kind == EventKind.FINAL:
                final_answer = event.text
                # Add a final step record if we had a thought
                if current.get("thought") and not any(
                    s.index == current.get("index", -1) for s in steps
                ):
                    steps.append(
                        Step(
                            index=current.get("index", len(steps)),
                            thought=current.get("thought", ""),
                            observation="",
                        )
                    )

            elif event.kind == EventKind.ERROR:
                error = event.text

        ok = error is None
        return PatternResult(
            answer=final_answer,
            steps=steps,
            iterations=iterations,
            ok=ok,
            error=error,
            metadata={"streaming": True},
        )
