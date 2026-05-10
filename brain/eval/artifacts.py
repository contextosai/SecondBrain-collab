"""Artifact inspection and evaluation helpers."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .models import ArtifactEvalRunSummary, ArtifactEvaluationCase, ArtifactRef, JudgeOutcome
from .store import EvalStore


def inspect_artifact(path: Path) -> ArtifactRef:
    candidate = Path(path).expanduser()
    media_type = (
        "application/json"
        if candidate.suffix.lower() == ".json"
        else ("text/markdown" if candidate.suffix.lower() == ".md" else "text/plain")
    )
    if not candidate.exists() or not candidate.is_file():
        return ArtifactRef(
            path=str(candidate), label=candidate.name, exists=False, media_type=media_type
        )
    raw = candidate.read_bytes()
    return ArtifactRef(
        path=str(candidate),
        label=candidate.name,
        media_type=media_type,
        exists=True,
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        metadata={"suffix": candidate.suffix.lower()},
    )


class ArtifactEvalRunner:
    """Deterministic artifact evaluation over one or more file paths."""

    def __init__(self, *, db_path: Path) -> None:
        self.store = EvalStore(db_path)

    def run(self, *, paths: list[Path], suite: str = "artifact") -> ArtifactEvalRunSummary:
        eval_run_id = self.store.start_run(suite=suite)
        cases: list[ArtifactEvaluationCase] = []
        failed = 0
        for index, path in enumerate(paths, start=1):
            case = self._evaluate_case(case_id=f"artifact_{index}", path=path)
            cases.append(case)
            if case.status != "passed":
                failed += 1
            self.store.record_case(
                eval_run_id=eval_run_id,
                case_id=case.case_id,
                status=case.status,
                expected={"required": True, "non_empty": True},
                actual={
                    "artifact": case.artifact.model_dump(mode="json"),
                    "outcomes": [item.model_dump(mode="json") for item in case.outcomes],
                },
                metrics={
                    "exists": 1.0 if case.artifact.exists else 0.0,
                    "size_bytes": case.artifact.size_bytes,
                    "judge_score": sum(item.score for item in case.outcomes),
                },
                reason=case.reason,
            )
        total = len(cases)
        passed = total - failed
        status = "passed" if failed == 0 else "failed"
        summary = {"total": total, "passed": passed, "failed": failed}
        self.store.finish_run(eval_run_id=eval_run_id, status=status, summary=summary)
        return ArtifactEvalRunSummary(
            eval_run_id=eval_run_id,
            suite=suite,
            status=status,
            total=total,
            passed=passed,
            failed=failed,
            cases=cases,
        )

    def _evaluate_case(self, *, case_id: str, path: Path) -> ArtifactEvaluationCase:
        artifact = inspect_artifact(path)
        outcomes: list[JudgeOutcome] = []
        if not artifact.exists:
            outcomes.append(
                JudgeOutcome(
                    judge="file_exists",
                    status="fail",
                    score=0.0,
                    explanation="Artifact file does not exist.",
                )
            )
            return ArtifactEvaluationCase(
                case_id=case_id,
                artifact=artifact,
                outcomes=outcomes,
                status="failed",
                reason="artifact_missing",
            )

        size_status = "pass" if artifact.size_bytes > 0 else "fail"
        outcomes.append(
            JudgeOutcome(
                judge="non_empty",
                status=size_status,
                score=1.0 if size_status == "pass" else 0.0,
                explanation="Artifact has content."
                if size_status == "pass"
                else "Artifact is empty.",
            )
        )
        if artifact.media_type == "application/json":
            try:
                json.loads(Path(artifact.path).read_text(encoding="utf-8"))
                outcomes.append(
                    JudgeOutcome(
                        judge="json_valid",
                        status="pass",
                        score=1.0,
                        explanation="Artifact parses as JSON.",
                    )
                )
            except Exception as exc:  # noqa: BLE001
                outcomes.append(
                    JudgeOutcome(
                        judge="json_valid",
                        status="fail",
                        score=0.0,
                        explanation=f"Artifact JSON parse failed: {exc}",
                    )
                )
        status = "passed" if all(item.status == "pass" for item in outcomes) else "failed"
        reason = "ok"
        if status != "passed":
            reason = "; ".join(item.explanation for item in outcomes if item.status != "pass")
        return ArtifactEvaluationCase(
            case_id=case_id,
            artifact=artifact,
            outcomes=outcomes,
            status=status,
            reason=reason,
        )
