"""Benchmark-candidate helpers shared by quality replay adapters."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from brain.autotune.schemas import BenchmarkCase
from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection

from .models import QualityReplayCase


def is_prompt_replay_target(replay_case: QualityReplayCase) -> bool:
    suffix = (
        replay_case.target_suite.split(":", 1)[1]
        if ":" in replay_case.target_suite
        else replay_case.target_suite
    )
    return bool(
        replay_case.target_suite.startswith("internal_replay:")
        and (
            suffix in {"repl_prompt", "chat", "prompt"}
            or str(replay_case.route or "").strip()
            or str(replay_case.lane or "").strip() == "repl_prompt"
        )
    )


def has_process_contract_failure(replay_case: QualityReplayCase) -> bool:
    return any(
        str(signature or "").startswith("process_contract_failed:")
        for signature in replay_case.failure_signatures
    )


def has_prompt_assertions(case: BenchmarkCase) -> bool:
    return bool(
        case.expected_outputs
        or case.expected_properties
        or case.forbidden_properties
        or case.expected_tools
        or case.allowed_tools
        or case.forbidden_tools
        or case.output_schema
    )


def benchmark_case_for_replay(
    replay_case: QualityReplayCase,
    *,
    work_db_path: Path,
    pack: str,
) -> BenchmarkCase | None:
    row = _linked_benchmark_candidate_row(replay_case, work_db_path=work_db_path)
    if row is None:
        return None
    candidate_id = str(row.get("candidate_id") or "").strip()
    metadata = _json_obj(row.get("metadata_json"))
    case_id = f"replay:{candidate_id}" if candidate_id else f"replay:{replay_case.case_id}"
    return BenchmarkCase(
        case_id=case_id,
        lane=str(row.get("lane") or replay_case.lane or "repl_prompt"),
        pack=pack,
        source=str(row.get("source") or "quality_replay"),
        query=str(row.get("query") or replay_case.case_id),
        source_candidate_id=candidate_id or None,
        origin=str(row.get("origin") or "real_failure"),
        enrichment_status=str(row.get("enrichment_status") or "complete"),
        expected_outputs=_json_list(row.get("expected_outputs_json")),
        expected_refs=_json_list(row.get("expected_refs_json")),
        expected_properties=_json_list(row.get("expected_properties_json")),
        forbidden_properties=_json_list(row.get("forbidden_properties_json")),
        expected_tools=_json_list(row.get("expected_tools_json")),
        allowed_tools=_json_list(row.get("allowed_tools_json")),
        forbidden_tools=_json_list(row.get("forbidden_tools_json")),
        expected_route=_optional_str(row.get("expected_route")),
        output_schema=_optional_str(row.get("output_schema")),
        provenance=None,
        metadata={
            **metadata,
            "quality_replay_case_id": replay_case.case_id,
            "source_quality_run_id": replay_case.source_quality_run_id,
        },
        severity=_int_in_range(row.get("severity"), default=1, minimum=1, maximum=5),
        difficulty_score=_float_value(row.get("difficulty_score")),
        reviewed_by_human=bool(row.get("reviewed_by_human") or False),
        review_notes=_optional_str(row.get("review_notes")),
        tags=_json_list(row.get("tags_json")),
    )


def _linked_benchmark_candidate_row(
    replay_case: QualityReplayCase,
    *,
    work_db_path: Path,
) -> dict[str, Any] | None:
    candidate_ids = _candidate_ids_for_replay(replay_case)
    db_path = resolve_db_path(work_db_path, StateDatabase.WORK)
    with get_connection(db_path) as conn:
        conn.row_factory = sqlite3.Row
        for candidate_id in candidate_ids:
            row = conn.execute(
                "SELECT * FROM autotune_benchmark_candidates WHERE candidate_id = ? LIMIT 1",
                (candidate_id,),
            ).fetchone()
            if row is not None:
                return dict(row)
        row = conn.execute(
            """
            SELECT *
            FROM autotune_benchmark_candidates
            WHERE source_type = 'quality_replay_case'
              AND source_ref = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (replay_case.case_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def _candidate_ids_for_replay(replay_case: QualityReplayCase) -> list[str]:
    metadata = replay_case.metadata if isinstance(replay_case.metadata, dict) else {}
    ids = [
        str(metadata.get("benchmark_candidate_id") or "").strip(),
        str(metadata.get("source_candidate_id") or "").strip(),
    ]
    source_metadata = metadata.get("source_metadata")
    if isinstance(source_metadata, dict):
        ids.append(str(source_metadata.get("benchmark_candidate_id") or "").strip())
    return list(dict.fromkeys(item for item in ids if item))


def _json_list(raw: Any) -> list[str]:
    if isinstance(raw, list | tuple | set):
        return [str(item).strip() for item in raw if str(item).strip()]
    if not isinstance(raw, str):
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return []
    if not isinstance(payload, list):
        return []
    return [str(item).strip() for item in payload if str(item).strip()]


def _json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _optional_str(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return 0.0


def _int_in_range(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        parsed = default
    return max(minimum, min(maximum, parsed))
