"""LLM-as-judge evaluators for SecondBrain.

Three evaluators are provided:

  evaluate_faithfulness(context, response, llm_fn)
      LLM-based. Is the response grounded in the retrieved context?
      Returns label "faithful" | "hallucinated", score 1.0 | 0.0.

  evaluate_relevance(query, context, llm_fn)
      LLM-based. Does the retrieved context address the query?
      Returns label "relevant" | "irrelevant", score 1.0 | 0.0.

  evaluate_retrieval_quality(query, facts)
      Heuristic (no LLM). Uses existing relevance_score values from
      RelevantFact objects to compute a mean retrieval score.
      Returns label "high_quality" | "low_quality", score in [0, 1].

LLMJudge wraps any LLMProvider into a simple (prompt: str) -> str callable
so evaluators stay decoupled from provider implementation details.

All functions are safe to call from background threads and never raise —
failures produce an EvalScore with kind="error".
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Literal

from brain.prompts import PromptStore

logger = logging.getLogger(__name__)

KindType = Literal["llm", "heuristic", "error"]

# ---------------------------------------------------------------------------
# EvalScore — the universal result type
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvalScore:
    """Evaluation result from any evaluator.

    Always capture ``explanation`` — without it, scores are unactionable.
    """

    name: str
    label: str  # categorical verdict, e.g. "faithful" | "hallucinated"
    score: float  # normalised numeric score in [0.0, 1.0]
    explanation: str  # one-sentence rationale — mandatory, never empty
    kind: KindType = "llm"  # how the score was produced

    def pretty(self) -> str:
        return (
            f"[{self.name}] {self.label} (score={self.score:.2f}, kind={self.kind})\n"
            f"  {self.explanation}"
        )


# ---------------------------------------------------------------------------
# LLMJudge — thin callable wrapper around any LLMProvider
# ---------------------------------------------------------------------------


class LLMJudge:
    """Wrap a LLMProvider so evaluators receive a simple (prompt: str) -> str callable.

    Also accepts a plain callable directly, making it easy to inject test stubs.

        judge = LLMJudge(provider)          # wraps LLMProvider
        judge = LLMJudge(lambda p: "ok")    # wraps any callable for tests
    """

    def __init__(self, provider_or_fn: Any, *, timeout_s: int = 30) -> None:
        self._fn = provider_or_fn
        self._timeout_s = timeout_s

    def __call__(self, prompt: str) -> str:
        if callable(self._fn) and not hasattr(self._fn, "generate"):
            return str(self._fn(prompt))
        try:
            result = self._fn.generate(
                messages=[{"role": "user", "content": prompt}],
                tools=[],
                timeout_s=self._timeout_s,
            )
            return result.text or ""
        except Exception as exc:
            logger.warning("LLMJudge call failed: %s", exc)
            return ""


# ---------------------------------------------------------------------------
# Prompt templates
# ---------------------------------------------------------------------------

_PROMPT_STORE = PromptStore(allow_overrides=False)

# ---------------------------------------------------------------------------
# LLM-based evaluators
# ---------------------------------------------------------------------------


def evaluate_faithfulness(
    context: str,
    response: str,
    llm_fn: Callable[[str], str],
) -> EvalScore:
    """Evaluate whether *response* is faithful to *context* using an LLM judge.

    Returns:
        EvalScore with label "faithful" (score=1.0) or "hallucinated" (score=0.0).
    """
    if not context.strip() or not response.strip():
        return EvalScore(
            name="faithfulness",
            label="skipped",
            score=0.0,
            explanation="Context or response was empty — evaluation skipped.",
            kind="error",
        )
    try:
        prompt = (
            _PROMPT_STORE.render(
                "evaluator.faithfulness",
                variables={
                    "context": context[:3000],
                    "response": response[:1500],
                },
            ).rendered_text
            or ""
        )
        raw = llm_fn(prompt)
        return _parse_binary_result(
            raw, name="faithfulness", positive="faithful", negative="hallucinated"
        )
    except Exception as exc:
        logger.warning("evaluate_faithfulness failed: %s", exc)
        return EvalScore(
            name="faithfulness",
            label="error",
            score=0.0,
            explanation=f"Evaluation failed: {exc}",
            kind="error",
        )


def evaluate_relevance(
    query: str,
    context: str,
    llm_fn: Callable[[str], str],
) -> EvalScore:
    """Evaluate whether *context* is relevant to *query* using an LLM judge.

    Returns:
        EvalScore with label "relevant" (score=1.0) or "irrelevant" (score=0.0).
    """
    if not query.strip() or not context.strip():
        return EvalScore(
            name="relevance",
            label="skipped",
            score=0.0,
            explanation="Query or context was empty — evaluation skipped.",
            kind="error",
        )
    try:
        prompt = (
            _PROMPT_STORE.render(
                "evaluator.relevance",
                variables={
                    "query": query[:500],
                    "context": context[:3000],
                },
            ).rendered_text
            or ""
        )
        raw = llm_fn(prompt)
        return _parse_binary_result(
            raw, name="relevance", positive="relevant", negative="irrelevant"
        )
    except Exception as exc:
        logger.warning("evaluate_relevance failed: %s", exc)
        return EvalScore(
            name="relevance",
            label="error",
            score=0.0,
            explanation=f"Evaluation failed: {exc}",
            kind="error",
        )


# ---------------------------------------------------------------------------
# Heuristic evaluator — no LLM required
# ---------------------------------------------------------------------------


def evaluate_retrieval_quality(
    query: str,
    facts: list[Any],
    *,
    high_quality_threshold: float = 0.5,
) -> EvalScore:
    """Heuristic retrieval quality using pre-computed relevance_score values.

    Uses the ``relevance_score`` attribute already present on
    ``RelevantFact`` objects — no LLM call required.

    Args:
        query: The original query string (used only for logging context).
        facts: List of RelevantFact objects (or any objects with a
               ``relevance_score`` float attribute, or plain dicts).
        high_quality_threshold: Mean score at or above which the label is
                                "high_quality".  Default 0.5.

    Returns:
        EvalScore with label "high_quality" | "low_quality" | "no_results".
    """
    if not facts:
        return EvalScore(
            name="retrieval_quality",
            label="no_results",
            score=0.0,
            explanation="No facts were retrieved for this query.",
            kind="heuristic",
        )

    scores: list[float] = []
    for fact in facts:
        if isinstance(fact, dict):
            s = fact.get("relevance_score", 0.0)
        else:
            s = getattr(fact, "relevance_score", 0.0)
        try:
            scores.append(float(s))
        except (TypeError, ValueError):
            scores.append(0.0)

    mean_score = sum(scores) / len(scores)
    label = "high_quality" if mean_score >= high_quality_threshold else "low_quality"
    top_score = max(scores)

    return EvalScore(
        name="retrieval_quality",
        label=label,
        score=round(mean_score, 4),
        explanation=(
            f"{len(facts)} fact(s) retrieved; mean relevance={mean_score:.2f}, top={top_score:.2f}."
        ),
        kind="heuristic",
    )


# ---------------------------------------------------------------------------
# Internal parsing helper
# ---------------------------------------------------------------------------


def _parse_binary_result(
    raw: str,
    *,
    name: str,
    positive: str,
    negative: str,
) -> EvalScore:
    """Parse a two-line LLM response: first line = label, second line = explanation."""
    lines = [ln.strip() for ln in raw.strip().splitlines() if ln.strip()]
    label_line = lines[0].lower() if lines else ""
    explanation = lines[1] if len(lines) > 1 else "No explanation provided."

    # Check negative before positive to avoid "relevant" matching inside "irrelevant".
    # Prefer exact match; fall back to substring only when needed.
    if label_line == negative or (negative in label_line and positive not in label_line):
        label, score = negative, 0.0
    elif label_line == positive or positive in label_line:
        label, score = positive, 1.0
    else:
        # Unparseable — conservative default
        label, score = negative, 0.0
        explanation = f"Could not parse label from response: {raw[:120]!r}"

    return EvalScore(
        name=name,
        label=label,
        score=score,
        explanation=explanation,
        kind="llm",
    )
