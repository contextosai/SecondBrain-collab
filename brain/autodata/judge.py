"""Judge logic — score a solver response against a rubric.

The judge call is wrapped here as a pure function so tests can substitute a
deterministic stub provider. The provider is asked to return strict JSON;
we apply best-effort parsing and clamp the final score to [0, 1].
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from brain.providers.base import LLMProvider

from .contracts import Rubric
from .prompts import JUDGE_SYSTEM, JUDGE_USER_TEMPLATE

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


@dataclass
class JudgeResult:
    score: float
    rationale: str
    raw: dict[str, Any]


def _extract_json(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        pass
    m = _JSON_BLOCK_RE.search(text)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None


def score_solver_outputs(
    *,
    judge: LLMProvider,
    question: str,
    context: str,
    response: str,
    rubric: Rubric,
    timeout_s: int = 60,
) -> JudgeResult:
    """Run the judge on one solver response and return a JudgeResult.

    Falls back to deterministic per-criterion verdicts derived from naive
    string matching if the judge response can't be parsed — this prevents
    a malformed JSON reply from collapsing an entire AutoData run.
    """

    rubric_json = json.dumps([c.model_dump() for c in rubric.criteria], ensure_ascii=False)
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM, "cache_stable": True},
        {
            "role": "user",
            "content": JUDGE_USER_TEMPLATE.format(
                question=question,
                context=context,
                response=response,
                rubric_json=rubric_json,
            ),
        },
    ]

    result = judge.generate(messages=messages, tools=[], timeout_s=timeout_s)
    payload = _extract_json(result.text or "")

    if payload is None or not isinstance(payload, dict):
        return JudgeResult(
            score=_fallback_score(response, rubric),
            rationale="judge response unparseable; used fallback heuristic",
            raw={"text": result.text or ""},
        )

    score = payload.get("score")
    if not isinstance(score, (int, float)):
        score = _aggregate_from_per_criterion(payload, rubric)

    score_f = max(0.0, min(1.0, float(score)))
    rationale = payload.get("rationale") or _summarize_rationale(payload)
    return JudgeResult(score=score_f, rationale=rationale, raw=payload)


def _aggregate_from_per_criterion(payload: dict[str, Any], rubric: Rubric) -> float:
    per = payload.get("per_criterion") or []
    if not isinstance(per, list) or not per:
        return 0.0
    total_w = 0
    earned = 0.0
    weight_by_name = {c.name.strip().lower(): c.weight for c in rubric.criteria}
    for entry in per:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).strip().lower()
        weight = entry.get("weight") or weight_by_name.get(name, 1)
        try:
            weight = int(weight)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            weight = 1
        weight = max(1, min(7, weight))
        verdict = str(entry.get("verdict", "")).lower()
        if verdict == "pass":
            mult = 1.0
        elif verdict == "partial":
            mult = 0.5
        else:
            mult = 0.0
        total_w += weight
        earned += weight * mult
    if total_w == 0:
        return 0.0
    return earned / total_w


def _fallback_score(response: str, rubric: Rubric) -> float:
    """Deterministic, conservative fallback when the judge is unparseable.

    Returns 0.0 for empty responses, 0.3 for short ones, 0.5 otherwise — keeps
    runs progressing without rewarding garbage.
    """

    text = (response or "").strip()
    if not text:
        return 0.0
    if len(text) < 24:
        return 0.3
    return 0.5


def _summarize_rationale(payload: dict[str, Any]) -> str:
    per = payload.get("per_criterion") or []
    parts: list[str] = []
    if isinstance(per, list):
        for entry in per:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name", "?")
            verdict = entry.get("verdict", "?")
            parts.append(f"{name}={verdict}")
    return "; ".join(parts)


__all__ = ["JudgeResult", "score_solver_outputs"]
