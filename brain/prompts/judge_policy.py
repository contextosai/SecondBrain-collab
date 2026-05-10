"""Default LLM-as-judge coverage policy for prompt templates."""

from __future__ import annotations

from brain.prompts.models import PromptJudgeSpec, PromptSpec


_BASELINE_RUNTIME_JUDGES: tuple[PromptJudgeSpec, ...] = (
    PromptJudgeSpec(
        prompt="evaluator.response_relevance",
        when_inputs_present=["request_text", "response_text", "rendered_prompt_text", "callsite"],
    ),
    PromptJudgeSpec(
        prompt="evaluator.response_completeness",
        when_inputs_present=["request_text", "response_text", "rendered_prompt_text", "callsite"],
    ),
    PromptJudgeSpec(
        prompt="evaluator.response_clarity",
        when_inputs_present=["request_text", "response_text", "rendered_prompt_text", "callsite"],
    ),
    PromptJudgeSpec(
        prompt="evaluator.response_faithfulness",
        when_inputs_present=[
            "request_text",
            "response_text",
            "context_text",
            "rendered_prompt_text",
            "callsite",
        ],
    ),
)


def effective_judges(spec: PromptSpec) -> tuple[PromptJudgeSpec, ...]:
    """Return prompt judges after applying the default coverage bundle."""
    if spec.kind == "grader":
        return tuple(spec.judges)
    if str(spec.metadata.get("judge_policy") or "").strip().lower() == "none":
        return tuple(spec.judges)
    return _dedupe_judges([*spec.judges, *_BASELINE_RUNTIME_JUDGES])


def coverage_prompt_ids(spec: PromptSpec) -> tuple[str, ...]:
    return tuple(judge.prompt for judge in effective_judges(spec))


def _dedupe_judges(judges: list[PromptJudgeSpec]) -> tuple[PromptJudgeSpec, ...]:
    deduped: list[PromptJudgeSpec] = []
    seen: set[tuple[str, str | None, tuple[str, ...]]] = set()
    for judge in judges:
        key = (
            judge.prompt,
            judge.version,
            tuple(judge.when_inputs_present),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(judge)
    return tuple(deduped)
