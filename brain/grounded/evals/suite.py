"""Eval suite runner for grounded reasoning."""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

from brain.grounded.evals.tasks import EvalTask
from brain.grounded.evals.judges.nuggets import grade_nuggets
from brain.grounded.evals.judges.citations import grade_citations
from brain.grounded.harness.agent import GroundedAgent
from brain.grounded.harness.trajectory import Trajectory, JudgeOutput

logger = logging.getLogger(__name__)


class EvalResult:
    """Result for a single eval task."""

    def __init__(
        self,
        task: EvalTask,
        trajectory: Trajectory,
        nugget_result: dict[str, Any],
        citation_result: dict[str, Any],
    ):
        self.task = task
        self.trajectory = trajectory
        self.nugget_result = nugget_result
        self.citation_result = citation_result

    @property
    def score(self) -> float:
        return float(self.nugget_result.get("total_score", 0.0))

    @property
    def passed(self) -> bool:
        return self.score >= 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task.id,
            "task_family": self.task.task_family.value,
            "score": self.score,
            "passed": self.passed,
            "nugget_completeness": self.nugget_result.get("completeness", 0.0),
            "citation_precision": self.citation_result.get("precision", 0.0),
            "search_count": self.trajectory.search_count(),
            "steps": len(self.trajectory.steps),
            "termination_reason": self.trajectory.termination_reason,
        }


class EvalSuiteResult:
    """Aggregated results across the whole eval suite."""

    def __init__(self, results: list[EvalResult], suite_id: str = ""):
        self.suite_id = suite_id or f"eval_{uuid.uuid4().hex[:10]}"
        self.results = results

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def failed(self) -> int:
        return self.total - self.passed

    @property
    def overall_score(self) -> float:
        if not self.results:
            return 0.0
        return sum(r.score for r in self.results) / len(self.results)

    def by_family(self) -> dict[str, dict[str, Any]]:
        families: dict[str, list[EvalResult]] = {}
        for r in self.results:
            fam = r.task.task_family.value
            families.setdefault(fam, []).append(r)
        return {
            fam: {
                "count": len(results),
                "passed": sum(1 for r in results if r.passed),
                "avg_score": sum(r.score for r in results) / len(results) if results else 0.0,
            }
            for fam, results in sorted(families.items())
        }

    def summary(self) -> dict[str, Any]:
        return {
            "suite_id": self.suite_id,
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "overall_score": round(self.overall_score, 4),
            "by_family": self.by_family(),
        }


def load_eval_tasks(tasks_dir: Path) -> list[EvalTask]:
    """Load eval tasks from JSONL files in a directory."""
    tasks: list[EvalTask] = []
    if not tasks_dir.exists():
        return tasks

    for path in sorted(tasks_dir.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").strip().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            data = json.loads(line)
            tasks.append(EvalTask.model_validate(data))

    for path in sorted(tasks_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for item in data:
                tasks.append(EvalTask.model_validate(item))
        elif isinstance(data, dict):
            tasks.append(EvalTask.model_validate(data))

    return tasks


def run_eval_suite(
    tasks: list[EvalTask],
    agent: GroundedAgent,
) -> EvalSuiteResult:
    """Run the eval suite against a grounded agent."""
    results: list[EvalResult] = []

    for task in tasks:
        logger.info("Running eval task: %s (%s)", task.id, task.task_family.value)
        trajectory = agent.answer(task.prompt, task_family=task.task_family.value)

        nugget_result = grade_nuggets(trajectory.final_answer, task.nuggets)
        citation_result = grade_citations(
            trajectory.final_answer,
            trajectory.unique_chunk_ids(),
            expected_evidence_ids=task.expected_evidence_ids or None,
        )

        trajectory.judge_outputs.append(
            JudgeOutput(
                judge_name="nuggets", score=nugget_result["total_score"], detail=nugget_result
            )
        )
        trajectory.judge_outputs.append(
            JudgeOutput(
                judge_name="citations", score=citation_result["precision"], detail=citation_result
            )
        )

        results.append(EvalResult(task, trajectory, nugget_result, citation_result))

    return EvalSuiteResult(results)
