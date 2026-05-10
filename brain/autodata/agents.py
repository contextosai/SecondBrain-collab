"""The four AutoData sub-agents wrapping LLMProvider calls.

Each agent exposes a small typed call surface so the orchestrator stays
provider-agnostic and tests can pass in deterministic stubs.

  ChallengerAgent    — generates a QAItem from a source document.
  QualityVerifierAgent — checks context-leak / rubric coverage / quality.
  WeakSolverAgent    — answers without scaffolding; expected to fail.
  StrongSolverAgent  — answers with CoT scaffolding; expected to succeed.
  JudgeAgent         — wraps :func:`brain.autodata.judge.score_solver_outputs`.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from brain.providers.base import LLMProvider

from .contracts import (
    QAItem,
    QualityVerifierReport,
    Rubric,
    RubricCriterion,
)
from .judge import JudgeResult, score_solver_outputs
from .prompts import (
    CHALLENGER_SYSTEM,
    CHALLENGER_USER_TEMPLATE,
    QV_SYSTEM,
    QV_USER_TEMPLATE,
    STRONG_SOLVER_SYSTEM,
    STRONG_SOLVER_USER_TEMPLATE,
    WEAK_SOLVER_SYSTEM,
    WEAK_SOLVER_USER_TEMPLATE,
)

logger = logging.getLogger(__name__)

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    m = _JSON_BLOCK_RE.search(text)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


# ──────────────────────────────────────────────────────────────────────────────
# Challenger


class ChallengerError(RuntimeError):
    """Raised when the challenger fails to produce a parseable QA item."""


@dataclass
class ChallengerAgent:
    provider: LLMProvider
    system_prompt: str = CHALLENGER_SYSTEM
    user_template: str = CHALLENGER_USER_TEMPLATE
    timeout_s: int = 90

    def propose(
        self,
        *,
        source_text: str,
        source_id: str,
        title: str = "",
        feedback_block: str = "This is the first round — no prior attempts.",
    ) -> QAItem:
        messages = [
            {"role": "system", "content": self.system_prompt},
            {
                "role": "user",
                "content": self.user_template.format(
                    title=title or source_id,
                    source_id=source_id,
                    source_text=source_text,
                    feedback_block=feedback_block,
                ),
            },
        ]
        result = self.provider.generate(
            messages=messages, tools=[], timeout_s=self.timeout_s
        )
        payload = _extract_json(result.text or "")
        if payload is None:
            raise ChallengerError(
                f"challenger returned unparseable text: {(result.text or '')[:200]!r}"
            )
        try:
            return _coerce_qa_item(payload)
        except Exception as exc:
            raise ChallengerError(f"challenger payload invalid: {exc}") from exc


def _coerce_qa_item(payload: dict[str, Any]) -> QAItem:
    """Be tolerant about minor schema drift (extra keys, weight types)."""

    rubric_obj = payload.get("rubric") or {}
    if isinstance(rubric_obj, list):  # tolerate flat list
        rubric_obj = {"criteria": rubric_obj}
    raw_criteria = rubric_obj.get("criteria") or []
    criteria: list[RubricCriterion] = []
    for raw in raw_criteria:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        desc = str(raw.get("description") or name).strip() or name
        try:
            weight = int(raw.get("weight", 1))
        except Exception:
            weight = 1
        weight = max(1, min(7, weight))
        criteria.append(
            RubricCriterion(name=name[:120], description=desc, weight=weight)
        )
    if not criteria:
        raise ValueError("rubric has no usable criteria")

    rubric = Rubric(criteria=criteria)

    qtype = str(payload.get("question_type", "reasoning")).strip().lower()
    if qtype not in {
        "factual",
        "reasoning",
        "synthesis",
        "comparison",
        "application",
        "evaluation",
    }:
        qtype = "reasoning"

    skills = payload.get("reasoning_skills") or []
    if not isinstance(skills, list):
        skills = []
    skills = [str(s).strip() for s in skills if str(s).strip()][:8]

    return QAItem(
        question=str(payload.get("question", "")).strip(),
        context=str(payload.get("context", "")).strip(),
        reference_answer=str(payload.get("reference_answer", "")).strip(),
        rubric=rubric,
        question_type=qtype,  # type: ignore[arg-type]
        reasoning_skills=skills,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Quality Verifier


@dataclass
class QualityVerifierAgent:
    provider: LLMProvider
    system_prompt: str = QV_SYSTEM
    user_template: str = QV_USER_TEMPLATE
    timeout_s: int = 60

    def review(self, *, item: QAItem, source_text: str) -> QualityVerifierReport:
        rubric_json = json.dumps(
            [c.model_dump() for c in item.rubric.criteria], ensure_ascii=False
        )
        messages = [
            {"role": "system", "content": self.system_prompt},
            {
                "role": "user",
                "content": self.user_template.format(
                    source_text=source_text,
                    question=item.question,
                    context=item.context,
                    reference_answer=item.reference_answer,
                    rubric_json=rubric_json,
                ),
            },
        ]
        result = self.provider.generate(
            messages=messages, tools=[], timeout_s=self.timeout_s
        )
        payload = _extract_json(result.text or "") or {}
        passed = bool(payload.get("passed", False))
        issues = payload.get("issues") or []
        if not isinstance(issues, list):
            issues = []
        issues = [str(i).strip() for i in issues if str(i).strip()][:8]
        feedback = str(payload.get("feedback") or "").strip()
        return QualityVerifierReport(passed=passed, feedback=feedback, issues=issues)


# ──────────────────────────────────────────────────────────────────────────────
# Solvers


@dataclass
class _BaseSolver:
    provider: LLMProvider
    system_prompt: str
    user_template: str
    timeout_s: int = 60

    def answer(self, *, question: str, context: str) -> str:
        messages = [
            {"role": "system", "content": self.system_prompt},
            {
                "role": "user",
                "content": self.user_template.format(
                    question=question, context=context
                ),
            },
        ]
        result = self.provider.generate(
            messages=messages, tools=[], timeout_s=self.timeout_s
        )
        return result.text or ""


@dataclass
class WeakSolverAgent(_BaseSolver):
    system_prompt: str = WEAK_SOLVER_SYSTEM
    user_template: str = WEAK_SOLVER_USER_TEMPLATE


@dataclass
class StrongSolverAgent(_BaseSolver):
    system_prompt: str = STRONG_SOLVER_SYSTEM
    user_template: str = STRONG_SOLVER_USER_TEMPLATE


# ──────────────────────────────────────────────────────────────────────────────
# Judge


@dataclass
class JudgeAgent:
    provider: LLMProvider
    timeout_s: int = 60

    def score(
        self,
        *,
        question: str,
        context: str,
        response: str,
        rubric: Rubric,
    ) -> JudgeResult:
        return score_solver_outputs(
            judge=self.provider,
            question=question,
            context=context,
            response=response,
            rubric=rubric,
            timeout_s=self.timeout_s,
        )


__all__ = [
    "ChallengerAgent",
    "ChallengerError",
    "JudgeAgent",
    "QualityVerifierAgent",
    "StrongSolverAgent",
    "WeakSolverAgent",
]
