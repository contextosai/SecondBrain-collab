"""Prompt templates for Mind Evolution + RCC in travel scope."""

from __future__ import annotations

import json
from typing import Any


def _pretty(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True)


def initial_solution_prompt(*, task: dict[str, Any]) -> str:
    return "\n".join(
        [
            "ME_INITIAL_SOLUTION",
            "You are generating one candidate solution for an optimization task.",
            "Return strict JSON with this shape only:",
            '{"solution": "<candidate text>"}',
            "Candidate text can be plain text or JSON, but must be a single string value.",
            "Task:",
            _pretty(task),
        ]
    )


def critic_prompt(
    *,
    task: dict[str, Any],
    parent_summaries: list[dict[str, Any]],
    focus: str,
) -> str:
    return "\n".join(
        [
            "ME_RCC_CRITIC",
            "Review the candidate set and evaluator feedback. Suggest actionable fixes.",
            "Return strict JSON with keys:",
            '{"issues": ["..."], "fix_strategy": "...", "draft": "<optional candidate string>"}',
            f"Focus: {focus}",
            "Task:",
            _pretty(task),
            "Candidates + feedback:",
            _pretty(parent_summaries),
        ]
    )


def author_prompt(
    *,
    task: dict[str, Any],
    parent_summaries: list[dict[str, Any]],
    critic_analysis: dict[str, Any],
) -> str:
    return "\n".join(
        [
            "ME_RCC_AUTHOR",
            "Produce exactly one refined candidate based on critic guidance.",
            "Return strict JSON with shape:",
            '{"solution": "<candidate text>"}',
            "No extra keys and no commentary.",
            "Task:",
            _pretty(task),
            "Parent candidates + feedback:",
            _pretty(parent_summaries),
            "Critic analysis:",
            _pretty(critic_analysis),
        ]
    )


def llm_diverse_reset_prompt(
    *,
    task: dict[str, Any],
    candidate_rows: list[dict[str, Any]],
    n_top: int,
) -> str:
    return "\n".join(
        [
            "ME_RESET_DIVERSE_SELECTION",
            "Pick high-quality and meaningfully different candidates for island reset seeding.",
            f'Return strict JSON: {{"indices": [i1, i2, ...]}} with exactly {n_top} indices.',
            "Indices refer to candidate_rows list positions.",
            "Prefer strong scores while avoiding near-duplicates.",
            "Task:",
            _pretty(task),
            "candidate_rows:",
            _pretty(candidate_rows),
        ]
    )
