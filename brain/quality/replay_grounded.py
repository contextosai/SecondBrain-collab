"""Grounded trajectory quality replay adapter."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.observability.metrics import compute_trajectory_metrics

from .models import QualityReplayCase
from .replay_core import ReplayExecutionRequest, ReplayExecutionResult, not_runnable


class GroundedTrajectoryReplayAdapter:
    """Replay grounded suite pressure against persisted trajectory evidence."""

    name = "grounded_trajectory"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        return _grounded_suite_id(request.replay_case) is not None

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        return _execute_grounded_replay(
            request.replay_case,
            work_db_path=request.work_db_path,
        )


def _execute_grounded_replay(
    replay_case: QualityReplayCase,
    *,
    work_db_path: Path,
) -> ReplayExecutionResult:
    suite_id = _grounded_suite_id(replay_case)
    if suite_id is None:
        return not_runnable(
            replay_case,
            adapter="grounded_trajectory",
            reason="not a grounded suite replay target",
        )
    db_path = work_db_path.parent / "grounded_rollouts.db"
    if not db_path.exists():
        return not_runnable(
            replay_case,
            adapter="grounded_trajectory",
            reason=f"grounded rollout database not found: {db_path}",
            expected={"suite_id": suite_id},
        )
    row = _grounded_trajectory_row(db_path, replay_case)
    if row is None:
        return not_runnable(
            replay_case,
            adapter="grounded_trajectory",
            reason="grounded replay requires at least one stored trajectory",
            expected={"suite_id": suite_id, "task_family": _grounded_task_family(replay_case)},
        )

    threshold = _score_threshold(replay_case)
    score = _float(row.get("score"))
    trajectory = _trajectory_from_row(row)
    actual = _grounded_actual(row, trajectory=trajectory)
    passed = score >= threshold
    reason = "grounded trajectory replay passed"
    if not passed:
        reason = f"grounded trajectory replay failed: score {score:.3f} < {threshold:.3f}"
    return ReplayExecutionResult(
        case_id=replay_case.case_id,
        adapter="grounded_trajectory",
        status="passed" if passed else "failed",
        passed=passed,
        runnable=True,
        score=score,
        reason=reason,
        expected={
            "suite_id": suite_id,
            "trajectory_id": row.get("trajectory_id"),
            "task_family": row.get("task_family") or "(none)",
            "min_score": threshold,
            "failure_signatures": list(replay_case.failure_signatures),
        },
        actual=actual,
        metrics={
            "runnable": 1.0,
            "score": score,
            "min_score": threshold,
            "step_count": actual.get("step_count", 0),
            "search_count": actual.get("search_count", 0),
            "citation_count": actual.get("citation_count", 0),
        },
        metadata={
            "source_suite_id": suite_id,
            "trajectory_id": row.get("trajectory_id"),
            "grounded_db_path": str(db_path),
        },
    )


def _grounded_suite_id(replay_case: QualityReplayCase) -> str | None:
    source_metadata = _source_metadata(replay_case)
    candidates = [
        source_metadata.get("suite_id"),
        replay_case.source_quality_run_id.removeprefix("suite:")
        if replay_case.source_quality_run_id.startswith("suite:")
        else "",
    ]
    for value in candidates:
        text = str(value or "").strip()
        if text.startswith("grounded:"):
            return text
    return None


def _grounded_trajectory_row(
    db_path: Path,
    replay_case: QualityReplayCase,
) -> dict[str, Any] | None:
    explicit_id = _grounded_trajectory_id(replay_case)
    task_family = _grounded_task_family(replay_case)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        if explicit_id:
            row = conn.execute(
                """
                SELECT trajectory_id, prompt, task_family, final_answer, termination_reason,
                       score, step_count, search_count, payload_json
                FROM grounded_trajectories
                WHERE trajectory_id = ?
                LIMIT 1
                """,
                (explicit_id,),
            ).fetchone()
            return dict(row) if row is not None else None
        if task_family is None:
            row = conn.execute(
                """
                SELECT trajectory_id, prompt, task_family, final_answer, termination_reason,
                       score, step_count, search_count, payload_json
                FROM grounded_trajectories
                ORDER BY score ASC, finished_at DESC
                LIMIT 1
                """
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT trajectory_id, prompt, task_family, final_answer, termination_reason,
                       score, step_count, search_count, payload_json
                FROM grounded_trajectories
                WHERE task_family = ?
                ORDER BY score ASC, finished_at DESC
                LIMIT 1
                """,
                (task_family,),
            ).fetchone()
    return dict(row) if row is not None else None


def _grounded_trajectory_id(replay_case: QualityReplayCase) -> str | None:
    source_metadata = _source_metadata(replay_case)
    for payload in (replay_case.metadata, source_metadata):
        for key in ("latest_failed_trajectory_id", "source_trajectory_id", "trajectory_id"):
            value = str(payload.get(key) or "").strip()
            if value:
                return value
    return None


def _grounded_task_family(replay_case: QualityReplayCase) -> str | None:
    source_metadata = _source_metadata(replay_case)
    suite_id = _grounded_suite_id(replay_case) or ""
    value = str(source_metadata.get("task_family") or "").strip()
    if not value and suite_id.startswith("grounded:"):
        value = suite_id.split(":", 1)[1]
    if value == "overall":
        return None
    if value == "(none)":
        return ""
    return value or None


def _grounded_actual(row: dict[str, Any], *, trajectory: Trajectory | None) -> dict[str, Any]:
    prompt = str(row.get("prompt") or "")
    final_answer = str(row.get("final_answer") or "")
    return {
        "trajectory_id": row.get("trajectory_id"),
        "task_family": row.get("task_family") or "(none)",
        "score": _float(row.get("score")),
        "termination_reason": row.get("termination_reason"),
        "prompt_sha256": _digest(prompt),
        "prompt_length": len(prompt),
        "final_answer_sha256": _digest(final_answer),
        "final_answer_length": len(final_answer),
        "step_count": _int(row.get("step_count")),
        "search_count": _int(row.get("search_count")),
        "citation_count": len(trajectory.citations) if trajectory is not None else 0,
        "trajectory_metrics": compute_trajectory_metrics(trajectory) if trajectory else {},
    }


def _trajectory_from_row(row: dict[str, Any]) -> Trajectory | None:
    raw = row.get("payload_json")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return Trajectory.model_validate(json.loads(raw))
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None


def _source_metadata(replay_case: QualityReplayCase) -> dict[str, Any]:
    value = replay_case.metadata.get("source_metadata")
    return value if isinstance(value, dict) else {}


def _score_threshold(replay_case: QualityReplayCase) -> float:
    source_metadata = _source_metadata(replay_case)
    for payload in (replay_case.metadata, source_metadata):
        try:
            value = payload.get("score_threshold")
        except AttributeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            continue
        if value is None:
            continue
        return max(0.0, min(1.0, _float(value)))
    return 0.5


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return 0.0


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return 0
