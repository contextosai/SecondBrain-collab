"""RCC (Refinement through Critical Conversation) engine."""

from __future__ import annotations

import json
from typing import Any, Callable, Sequence

from brain.travel.evolution import prompts
from brain.travel.evolution.llm_iface import LLM, LLMResult
from brain.travel.evolution.types import Candidate


class RCCError(RuntimeError):
    """Raised when RCC cannot produce parseable outputs after retries."""


class RCCEngine:
    """Two-role critic/author refinement over candidate solutions."""

    def __init__(
        self,
        llm: LLM,
        *,
        n_retries: int,
        on_llm_result: Callable[[LLMResult], None] | None = None,
        timeout_s: int = 60,
    ):
        if n_retries < 1:
            raise ValueError("n_retries must be >= 1")
        self._llm = llm
        self._n_retries = n_retries
        self._on_llm_result = on_llm_result
        self._timeout_s = timeout_s

    def initial_solution(self, task: dict[str, Any]) -> str:
        """Generate a fresh solution candidate for initialization."""

        prompt = prompts.initial_solution_prompt(task=task)
        payload = self._generate_json(prompt, required_key="solution")
        return str(payload["solution"]).strip()

    def refine(
        self,
        *,
        task: dict[str, Any],
        parents: Sequence[Candidate],
        focus: str,
    ) -> str:
        """Run critic->author turn and return one refined solution string."""

        parent_summaries = [_summarize_candidate(cand) for cand in parents]

        critic = self._generate_json(
            prompts.critic_prompt(task=task, parent_summaries=parent_summaries, focus=focus),
            required_keys=("issues", "fix_strategy", "draft"),
        )

        author = self._generate_json(
            prompts.author_prompt(
                task=task,
                parent_summaries=parent_summaries,
                critic_analysis=critic,
            ),
            required_key="solution",
        )
        return str(author["solution"]).strip()

    def _generate_json(
        self,
        prompt: str,
        *,
        required_key: str | None = None,
        required_keys: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        errors: list[str] = []
        for attempt in range(1, self._n_retries + 1):
            result = self._llm.generate(prompt, timeout_s=self._timeout_s)
            if self._on_llm_result is not None:
                self._on_llm_result(result)
            payload, error = _parse_json_object(result.text)
            if error is not None:
                errors.append(f"attempt={attempt} parse_error={error}")
                continue

            if required_key is not None and required_key not in payload:
                errors.append(f"attempt={attempt} missing_key={required_key}")
                continue
            if required_keys is not None:
                missing = [key for key in required_keys if key not in payload]
                if missing:
                    errors.append(f"attempt={attempt} missing_keys={','.join(missing)}")
                    continue
            return payload

        raise RCCError("RCC output unparsable/invalid after retries: " + " | ".join(errors))


def _summarize_candidate(candidate: Candidate) -> dict[str, Any]:
    return {
        "candidate_id": candidate.candidate_id,
        "score": candidate.score,
        "is_valid": candidate.is_valid,
        "feedback": candidate.feedback,
        "solution": candidate.solution_text,
    }


def _parse_json_object(text: str) -> tuple[dict[str, Any], str | None]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        if "\n" in raw:
            raw = raw.split("\n", 1)[1]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, str(exc)
    if not isinstance(obj, dict):
        return {}, "top-level JSON must be an object"
    return obj, None
