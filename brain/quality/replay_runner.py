"""Persistence runner for executable quality replay cases."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from brain.eval import EvalStore
from brain.state.db import get_connection

from .models import QualityReplayCase, utc_now
from .replay_execution import execute_replay_case


def run_quality_replay_case(
    *,
    replay_case: QualityReplayCase,
    settings: Any,
    work_db_path: Path,
    reload_replay_case: Callable[[str], QualityReplayCase | None],
) -> dict[str, Any]:
    """Execute a replay case and persist eval/evidence-link records."""
    result = execute_replay_case(replay_case, work_db_path=work_db_path)
    eval_status = "passed" if result.passed else "failed"
    store = EvalStore(settings.paths.db_path)
    source_eval_run_id = replay_case.eval_run_id
    eval_run_id = store.start_run(suite=replay_case.target_suite)
    store.record_case(
        eval_run_id=eval_run_id,
        case_id=replay_case.case_id,
        status=eval_status,
        expected=result.expected,
        actual=result.actual,
        metrics=result.metrics,
        reason=result.reason,
        record_failure=not result.passed,
    )
    store.finish_run(
        eval_run_id=eval_run_id,
        status=eval_status,
        summary={
            "total": 1,
            "passed": 1 if result.passed else 0,
            "failed": 0 if result.passed else 1,
            "replay_case_id": replay_case.case_id,
            "adapter": result.adapter,
            "runnable": result.runnable,
            "score": result.score,
            "reason": result.reason,
            "source_eval_run_id": source_eval_run_id,
        },
    )
    updated = _record_replay_execution(
        replay_case=replay_case,
        work_db_path=work_db_path,
        eval_run_id=eval_run_id,
        source_eval_run_id=source_eval_run_id,
        result=result.to_dict(),
        reload_replay_case=reload_replay_case,
    )
    return {
        "status": result.status,
        "eval_run_id": eval_run_id,
        "target_suite": replay_case.target_suite,
        "result": result.to_dict(),
        "replay_case": updated.model_dump(mode="json"),
    }


def _record_replay_execution(
    *,
    replay_case: QualityReplayCase,
    work_db_path: Path,
    eval_run_id: str,
    source_eval_run_id: str | None,
    result: dict[str, Any],
    reload_replay_case: Callable[[str], QualityReplayCase | None],
) -> QualityReplayCase:
    metadata = {
        **replay_case.metadata,
        "latest_replay_result": result,
        "latest_replay_eval_run_id": eval_run_id,
        "resolution_status": "fixed" if result.get("passed") else "still_failing",
        "resolution_evidence": {
            "eval_run_id": eval_run_id,
            "adapter": result.get("adapter"),
            "status": result.get("status"),
            "score": result.get("score"),
            "reason": result.get("reason"),
        },
    }
    if result.get("passed"):
        metadata["resolved_at"] = utc_now()
        metadata["resolved_by_eval_run_id"] = eval_run_id
    if source_eval_run_id:
        metadata["source_replay_eval_run_id"] = source_eval_run_id
    status = str(result.get("status") or "failed")
    updated = replay_case.model_copy(
        update={
            "status": status,
            "eval_run_id": eval_run_id,
            "metadata": metadata,
        }
    )
    now = utc_now()
    with get_connection(work_db_path) as conn:
        conn.execute(
            """
            UPDATE quality_replay_cases
            SET status = ?,
                eval_run_id = ?,
                case_json = ?,
                updated_at = ?
            WHERE case_id = ?
            """,
            (status, eval_run_id, updated.model_dump_json(), now, updated.case_id),
        )
        conn.execute(
            """
            INSERT INTO quality_replay_evidence_links (
                link_id, replay_case_id, source_quality_run_id, trace_id, session_id,
                failure_signatures_json, eval_run_id, promotion_state, metadata_json,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(link_id) DO UPDATE SET
                eval_run_id=excluded.eval_run_id,
                promotion_state=excluded.promotion_state,
                metadata_json=excluded.metadata_json,
                updated_at=excluded.updated_at
            """,
            (
                f"qrel_replay_result:{eval_run_id}",
                updated.case_id,
                updated.source_quality_run_id,
                updated.trace_id,
                updated.session_id,
                json.dumps(updated.failure_signatures, ensure_ascii=True, sort_keys=True),
                eval_run_id,
                status,
                json.dumps(metadata, ensure_ascii=True, sort_keys=True),
                now,
            ),
        )
    return reload_replay_case(updated.case_id) or updated


__all__ = ["run_quality_replay_case"]
