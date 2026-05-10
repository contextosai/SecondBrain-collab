"""Filesystem-backed experience artifacts for autotune harness search."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from brain.autotune.schemas import CandidateRun, EvaluationResult, MutationProposal
from brain.autotune.trace_summary import summarize_evaluation_result


class ExperienceSourceFile(BaseModel):
    """One source snapshot copied into an experience directory."""

    path: str
    artifact_path: str | None = None
    exists: bool = True
    size_bytes: int = 0
    sha256: str | None = None
    skipped_reason: str | None = None


class HarnessExperienceRecord(BaseModel):
    """Indexable summary of one evaluated candidate harness."""

    run_id: str
    lane: str
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    primary_metric_name: str
    primary_metric_value: float | None = None
    primary_direction: str = "max"
    baseline_primary_value: float | None = None
    raw_primary_gain: float | None = None
    effective_primary_gain: float | None = None
    guard_metrics: dict[str, float | int | bool | str] = Field(default_factory=dict)
    cost_metrics: dict[str, float] = Field(default_factory=dict)
    idea_summary: str
    failure_reason: str | None = None
    failure_class: str | None = None
    trace_id: str | None = None
    pack: str | None = None
    requested_pack: str | None = None
    effective_pack: str | None = None
    mutation_strategy: str | None = None
    candidate_commit: str
    parent_commit: str
    files_touched: list[str] = Field(default_factory=list)
    source_files: list[ExperienceSourceFile] = Field(default_factory=list)
    case_trace_count: int = 0
    failure_patterns: list[str] = Field(default_factory=list)
    layer_outcome_counts: dict[str, dict[str, int]] = Field(default_factory=dict)
    artifact_dir: str
    manifest_file: str
    score_file: str | None = None
    proposal_file: str | None = None
    context_file: str | None = None
    diff_file: str | None = None
    trace_summary_file: str | None = None
    trace_files: list[str] = Field(default_factory=list)

    def compact(self) -> dict[str, Any]:
        """Return a proposer-friendly summary with stable paths."""
        return {
            "run_id": self.run_id,
            "lane": self.lane,
            "status": self.status,
            "primary_metric_name": self.primary_metric_name,
            "primary_metric_value": self.primary_metric_value,
            "baseline_primary_value": self.baseline_primary_value,
            "effective_primary_gain": self.effective_primary_gain,
            "cost_metrics": self.cost_metrics,
            "idea_summary": self.idea_summary,
            "failure_class": self.failure_class,
            "failure_reason": self.failure_reason,
            "trace_id": self.trace_id,
            "pack": self.pack,
            "mutation_strategy": self.mutation_strategy,
            "files_touched": self.files_touched,
            "artifact_dir": self.artifact_dir,
            "score_file": self.score_file,
            "trace_files": self.trace_files,
            "trace_summary_file": self.trace_summary_file,
            "failure_patterns": self.failure_patterns,
            "layer_outcome_counts": self.layer_outcome_counts,
            "source_files": [item.path for item in self.source_files if item.exists],
        }


class HarnessExperienceStore:
    """Write and query full-history autotune candidate experience."""

    def __init__(self, artifacts_root: Path):
        self.artifacts_root = Path(artifacts_root)

    def lane_root(self, lane: str) -> Path:
        return self.artifacts_root / "lanes" / lane / "experience"

    def run_root(self, *, lane: str, run_id: str) -> Path:
        return self.lane_root(lane) / run_id

    def write_candidate(
        self,
        *,
        run: CandidateRun,
        primary_direction: str = "max",
        workspace_root: Path | None = None,
        baseline_eval: EvaluationResult | None = None,
        candidate_eval: EvaluationResult | None = None,
        proposal: MutationProposal | None = None,
        mutation_context: dict[str, Any] | None = None,
    ) -> HarnessExperienceRecord:
        root = self.run_root(lane=run.lane, run_id=run.run_id)
        traces_root = root / "traces"
        source_root = root / "source"
        traces_root.mkdir(parents=True, exist_ok=True)
        source_root.mkdir(parents=True, exist_ok=True)

        score_file = root / "scores.json"
        _write_json(
            score_file,
            {
                "run": run,
                "baseline_eval": baseline_eval,
                "candidate_eval": candidate_eval,
                "judge_summary": run.judge_summary,
                "confirmation_result": run.confirmation_result,
            },
        )

        proposal_file: Path | None = None
        if proposal is not None:
            proposal_file = root / "proposal.json"
            _write_json(proposal_file, proposal)

        context_file: Path | None = None
        if mutation_context is not None:
            context_file = root / "mutation_context.json"
            _write_json(context_file, _scrub_context(mutation_context))

        diff_file: Path | None = None
        if run.diff_text:
            diff_file = root / "diff.patch"
            diff_file.write_text(run.diff_text, encoding="utf-8")

        trace_files: list[Path] = []
        if baseline_eval is not None:
            path = traces_root / "baseline_cases.jsonl"
            _write_case_jsonl(path, baseline_eval)
            trace_files.append(path)
        if candidate_eval is not None:
            path = traces_root / "candidate_cases.jsonl"
            _write_case_jsonl(path, candidate_eval)
            trace_files.append(path)
        trace_summary_file: Path | None = None
        trace_summary_payload = _trace_summary_payload(
            baseline_eval=baseline_eval,
            candidate_eval=candidate_eval,
        )
        if trace_summary_payload:
            trace_summary_file = root / "trace_summary.json"
            _write_json(trace_summary_file, trace_summary_payload)

        source_files = self._copy_source_files(
            workspace_root=workspace_root,
            file_paths=_source_paths(run=run, proposal=proposal),
            source_root=source_root,
        )
        case_trace_count = sum(
            len(item.case_details) for item in (baseline_eval, candidate_eval) if item is not None
        )
        candidate_trace_summary = (
            trace_summary_payload.get("candidate") if trace_summary_payload else {}
        )
        record = HarnessExperienceRecord(
            run_id=run.run_id,
            lane=run.lane,
            status=run.status,
            started_at=run.started_at,
            finished_at=run.finished_at,
            primary_metric_name=run.primary_metric_name,
            primary_metric_value=run.primary_metric_value,
            primary_direction=primary_direction,
            baseline_primary_value=run.baseline_primary_value,
            raw_primary_gain=run.raw_primary_gain,
            effective_primary_gain=run.effective_primary_gain,
            guard_metrics=run.guard_metrics,
            cost_metrics=_cost_metrics(run),
            idea_summary=run.idea_summary,
            failure_reason=run.failure_reason,
            failure_class=run.failure_class,
            trace_id=run.trace_id,
            pack=run.pack,
            requested_pack=_metadata_str(run, "requested_pack"),
            effective_pack=_metadata_str(run, "effective_pack"),
            mutation_strategy=_metadata_str(run, "mutation_strategy"),
            candidate_commit=run.candidate_commit,
            parent_commit=run.parent_commit,
            files_touched=run.files_touched,
            source_files=source_files,
            case_trace_count=case_trace_count,
            failure_patterns=_summary_failure_patterns(candidate_trace_summary),
            layer_outcome_counts=_summary_layer_counts(candidate_trace_summary),
            artifact_dir=str(root),
            manifest_file=str(root / "manifest.json"),
            score_file=str(score_file),
            proposal_file=str(proposal_file) if proposal_file else None,
            context_file=str(context_file) if context_file else None,
            diff_file=str(diff_file) if diff_file else None,
            trace_summary_file=str(trace_summary_file) if trace_summary_file else None,
            trace_files=[str(path) for path in trace_files],
        )
        _write_json(root / "manifest.json", record)
        return record

    def list_records(
        self,
        *,
        lane: str,
        limit: int | None = None,
        statuses: set[str] | None = None,
    ) -> list[HarnessExperienceRecord]:
        records: list[HarnessExperienceRecord] = []
        for manifest in self.lane_root(lane).glob("*/manifest.json"):
            record = self._load_manifest(manifest)
            if record is None:
                continue
            if statuses is not None and record.status not in statuses:
                continue
            records.append(record)
        records.sort(key=lambda item: item.started_at or datetime.min, reverse=True)
        return records[:limit] if limit is not None else records

    def get_record(self, *, lane: str, run_id: str) -> HarnessExperienceRecord | None:
        return self._load_manifest(self.run_root(lane=lane, run_id=run_id) / "manifest.json")

    def search_records(
        self, *, lane: str, query: str, limit: int = 20
    ) -> list[HarnessExperienceRecord]:
        lowered = query.lower().strip()
        if not lowered:
            return self.list_records(lane=lane, limit=limit)
        matches: list[HarnessExperienceRecord] = []
        for record in self.list_records(lane=lane):
            haystack = " ".join(
                [
                    record.run_id,
                    record.status,
                    record.idea_summary,
                    record.failure_reason or "",
                    record.failure_class or "",
                    record.mutation_strategy or "",
                    " ".join(record.files_touched),
                ]
            ).lower()
            if lowered in haystack:
                matches.append(record)
            if len(matches) >= limit:
                break
        return matches

    def pareto_frontier(
        self,
        *,
        lane: str,
        primary_direction: str = "max",
        limit: int | None = None,
    ) -> list[HarnessExperienceRecord]:
        candidates = [
            record
            for record in self.list_records(lane=lane)
            if record.primary_metric_value is not None and record.status in {"kept", "reverted"}
        ]
        frontier = _pareto_frontier(candidates, primary_direction=primary_direction)
        return frontier[:limit] if limit is not None else frontier

    def build_proposer_context(
        self,
        *,
        lane: str,
        primary_direction: str = "max",
        limit: int = 8,
    ) -> dict[str, Any]:
        recent = self.list_records(lane=lane, limit=limit)
        frontier = self.pareto_frontier(lane=lane, primary_direction=primary_direction, limit=limit)
        failures = [
            record
            for record in self.list_records(lane=lane, limit=limit * 2)
            if record.status in {"failed", "timeout", "reverted"}
        ][:limit]
        return {
            "experience_root": str(self.lane_root(lane)),
            "total_records": len(self.list_records(lane=lane)),
            "recent": [record.compact() for record in recent],
            "frontier": [record.compact() for record in frontier],
            "failures": [record.compact() for record in failures],
        }

    def _copy_source_files(
        self,
        *,
        workspace_root: Path | None,
        file_paths: list[str],
        source_root: Path,
    ) -> list[ExperienceSourceFile]:
        records: list[ExperienceSourceFile] = []
        for raw_path in file_paths:
            rel = _safe_relative_path(raw_path, workspace_root=workspace_root)
            if rel is None:
                records.append(
                    ExperienceSourceFile(
                        path=raw_path,
                        exists=False,
                        skipped_reason="outside_workspace_or_unsafe_path",
                    )
                )
                continue
            if workspace_root is None:
                records.append(
                    ExperienceSourceFile(path=str(rel), exists=False, skipped_reason="no_workspace")
                )
                continue
            src = workspace_root / rel
            if not src.exists() or not src.is_file():
                records.append(ExperienceSourceFile(path=str(rel), exists=False))
                continue
            data = src.read_bytes()
            dest = source_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            records.append(
                ExperienceSourceFile(
                    path=str(rel),
                    artifact_path=str(dest),
                    size_bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                )
            )
        return records

    def _load_manifest(self, manifest: Path) -> HarnessExperienceRecord | None:
        if not manifest.exists():
            return None
        try:
            return HarnessExperienceRecord.model_validate_json(manifest.read_text(encoding="utf-8"))
        except Exception:
            return None


def _pareto_frontier(
    records: list[HarnessExperienceRecord], *, primary_direction: str
) -> list[HarnessExperienceRecord]:
    frontier: list[HarnessExperienceRecord] = []
    for candidate in records:
        if any(
            _dominates(other, candidate, primary_direction=primary_direction)
            for other in records
            if other.run_id != candidate.run_id
        ):
            continue
        frontier.append(candidate)
    frontier.sort(
        key=lambda item: (
            _quality_sort_value(item, primary_direction=primary_direction),
            sum(item.cost_metrics.values()),
            item.started_at or datetime.min,
        )
    )
    return frontier


def _quality_sort_value(record: HarnessExperienceRecord, *, primary_direction: str) -> float:
    value = record.primary_metric_value
    if value is None:
        return float("inf")
    return value if primary_direction == "min" else -value


def _dominates(
    left: HarnessExperienceRecord,
    right: HarnessExperienceRecord,
    *,
    primary_direction: str,
) -> bool:
    if left.primary_metric_value is None or right.primary_metric_value is None:
        return False
    if primary_direction == "min":
        quality_better_or_equal = left.primary_metric_value <= right.primary_metric_value
        quality_strict = left.primary_metric_value < right.primary_metric_value
    else:
        quality_better_or_equal = left.primary_metric_value >= right.primary_metric_value
        quality_strict = left.primary_metric_value > right.primary_metric_value
    cost_keys = set(left.cost_metrics) | set(right.cost_metrics)
    costs_better_or_equal = all(
        left.cost_metrics.get(key, 0.0) <= right.cost_metrics.get(key, 0.0) for key in cost_keys
    )
    cost_strict = any(
        left.cost_metrics.get(key, 0.0) < right.cost_metrics.get(key, 0.0) for key in cost_keys
    )
    return quality_better_or_equal and costs_better_or_equal and (quality_strict or cost_strict)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_jsonable(value), ensure_ascii=True, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _write_case_jsonl(path: Path, result: EvaluationResult) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for detail in result.case_details:
            handle.write(json.dumps(_jsonable(detail), ensure_ascii=True, sort_keys=True) + "\n")


def _trace_summary_payload(
    *,
    baseline_eval: EvaluationResult | None,
    candidate_eval: EvaluationResult | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if baseline_eval is not None:
        payload["baseline"] = _trace_summary_for_result(baseline_eval)
    if candidate_eval is not None:
        payload["candidate"] = _trace_summary_for_result(candidate_eval)
    return payload


def _trace_summary_for_result(result: EvaluationResult) -> dict[str, Any]:
    summary = result.metadata.get("trace_summary")
    return summary if isinstance(summary, dict) else summarize_evaluation_result(result)


def _summary_failure_patterns(summary: Any) -> list[str]:
    if not isinstance(summary, dict):
        return []
    counts = summary.get("failure_pattern_counts")
    if isinstance(counts, dict):
        return [str(key) for key, value in counts.items() if isinstance(value, int) and value > 0]
    patterns: list[str] = []
    for case in summary.get("cases", []):
        if isinstance(case, dict):
            patterns.extend(str(item) for item in case.get("failure_patterns", []))
    return _dedupe_strings(patterns)


def _summary_layer_counts(summary: Any) -> dict[str, dict[str, int]]:
    if not isinstance(summary, dict):
        return {}
    counts = summary.get("layer_outcome_counts")
    if not isinstance(counts, dict):
        return {}
    normalized: dict[str, dict[str, int]] = {}
    for layer, outcomes in counts.items():
        if not isinstance(outcomes, dict):
            continue
        normalized[str(layer)] = {
            str(outcome): int(value)
            for outcome, value in outcomes.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        }
    return normalized


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _dedupe_strings(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _scrub_context(context: dict[str, Any]) -> dict[str, Any]:
    skipped = {"llm_provider", "provider", "ctx", "event_log"}
    return {key: _jsonable(value) for key, value in context.items() if key not in skipped}


def _source_paths(*, run: CandidateRun, proposal: MutationProposal | None) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in [*run.files_touched, *((proposal.files if proposal is not None else []) or [])]:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _safe_relative_path(raw_path: str, *, workspace_root: Path | None) -> Path | None:
    path = Path(raw_path)
    if path.is_absolute():
        if workspace_root is None:
            return None
        try:
            path = path.relative_to(workspace_root)
        except ValueError:
            return None
    if any(part in {"", ".", ".."} for part in path.parts):
        return None
    return path


def _cost_metrics(run: CandidateRun) -> dict[str, float]:
    metrics: dict[str, float] = {
        "duration_sec": float(run.duration_sec or 0.0),
        "lines_added": float(run.lines_added or 0),
    }
    if run.token_usage is not None:
        metrics["token_usage"] = float(run.token_usage)
    for key, value in run.guard_metrics.items():
        lowered = key.lower()
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        if any(token in lowered for token in ("latency", "cost", "token", "context")):
            metrics[key] = float(value)
    return metrics


def _metadata_str(run: CandidateRun, key: str) -> str | None:
    value = run.metadata.get(key)
    return str(value) if value is not None else None
