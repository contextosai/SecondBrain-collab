"""ReflectionEngine — encapsulates the per-turn reflection step.

Extracted from ``AgentHarness._reflect``.  Key improvements over the original:

  1. **Budget-aware** — consumes a ``TurnBudget.claim_reflection()`` token before
     calling the LLM; skips silently if the budget is exhausted.

  2. **Deadline-respecting** — uses ``budget.remaining_s()`` as the LLM timeout
     so a reflection call cannot run past the turn deadline.

  3. **Stateless** — the engine holds no per-turn mutable state; all mutable
     objects are passed in per call.

  4. **Typed output** — always returns a ``ReflectionResult`` (success or stub)
     so callers don't need to handle None.
"""

from __future__ import annotations

import logging
from typing import Any

from brain.agent.thinking import ReflectionResult, ThinkingManager
from brain.agent.turn_budget import TurnBudget
from brain.obs.tracing import get_tracer as _get_tracer
from brain.providers import LLMProvider

logger = logging.getLogger(__name__)
_TRACER = _get_tracer("secondbrain.agent")

_REFLECTION_SYSTEM = (
    "You are a reflective assistant evaluating your own progress. "
    "Be concise and honest about what is working and what needs improvement."
)
_REFLECTION_TIMEOUT_S = 30


def _set_llm_span_input(otel_span: Any, *, model_name: str) -> None:
    try:
        from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes

        otel_span.set_attribute(
            SpanAttributes.OPENINFERENCE_SPAN_KIND,
            OpenInferenceSpanKindValues.LLM.value,
        )
        if model_name:
            otel_span.set_attribute(SpanAttributes.LLM_MODEL_NAME, model_name)
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass


def _set_llm_span_output(otel_span: Any, *, result: Any) -> None:
    try:
        from openinference.semconv.trace import SpanAttributes

        otel_span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_PROMPT, result.input_tokens)
        otel_span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_COMPLETION, result.output_tokens)
        if result.text:
            otel_span.set_attribute(SpanAttributes.OUTPUT_VALUE, result.text[:2000])
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass


class ReflectionEngine:
    """Executes a single reflection step within a tool-calling loop.

    This class is stateless: all turn-scoped objects are passed to ``reflect()``.
    One instance can be shared across turns (and even across parallel sessions if
    desired, since no mutable per-instance state is modified during execution).
    """

    def __init__(
        self,
        *,
        provider: LLMProvider,
        thinking_manager: ThinkingManager,
        callbacks: Any,
    ) -> None:
        self._provider = provider
        self._thinking = thinking_manager
        self._callbacks = callbacks

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def should_reflect(self) -> bool:
        """Delegate to ThinkingManager's scheduling logic."""
        return self._thinking.should_reflect()

    def reflect(
        self,
        *,
        messages: list[dict[str, Any]],
        tool_results: list[dict[str, Any]],
        budget: TurnBudget,
    ) -> ReflectionResult:
        """Run a reflection step if the budget allows; always returns a result.

        When the reflection budget is exhausted or the turn deadline has passed,
        returns a stub ``ReflectionResult`` with ``should_continue=True`` so the
        main loop is unaffected.

        Args:
            messages: The current conversation message list (read-only).
            tool_results: Lightweight tool result feed from ``TurnRuntimeState``.
            budget: The current turn budget; a reflection token is claimed before
                    the LLM call.

        Returns:
            A ``ReflectionResult`` (either from the LLM or a stub on skip/failure).
        """
        # Claim a reflection slot; skip if budget exhausted or deadline passed
        if not budget.claim_reflection():
            logger.debug("ReflectionEngine: reflection budget exhausted — skipping")
            return ReflectionResult(reflection="[budget exhausted]", should_continue=True)

        if budget.is_expired():
            logger.debug("ReflectionEngine: turn deadline expired — skipping reflection")
            return ReflectionResult(reflection="[deadline expired]", should_continue=True)

        reflection_prompt = self._thinking.get_reflection_prompt(
            messages=messages,
            tool_results=tool_results,
        )

        timeout_s = min(_REFLECTION_TIMEOUT_S, max(5, int(budget.remaining_s())))

        try:
            reflect_model = str(getattr(self._provider, "model", "") or "")
            with _TRACER.start_as_current_span("secondbrain.agent.reflect") as otel_span:
                _set_llm_span_input(otel_span, model_name=reflect_model)
                result = self._provider.generate(
                    messages=[
                        {"role": "system", "content": _REFLECTION_SYSTEM, "cache_stable": True},
                        {"role": "user", "content": reflection_prompt},
                    ],
                    tools=[],
                    timeout_s=timeout_s,
                )
                _set_llm_span_output(otel_span, result=result)

            reflection_text = result.text.strip() if result.text else "No reflection generated."
            reflection_result = ReflectionResult(
                reflection=reflection_text,
                should_continue=True,
            )
            self._thinking.record_reflection(reflection_result)
            self._callbacks.on_reflection(reflection_result)
            return reflection_result

        except Exception:
            logger.debug("ReflectionEngine: reflection step failed", exc_info=True)
            return ReflectionResult(reflection="[reflection failed]", should_continue=True)
