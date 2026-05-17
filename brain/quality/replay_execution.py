"""Executable replay adapters for quality replay cases."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from brain.autotune.evaluators.prompts import PromptEvaluator
from brain.autotune.registry import LaneRegistry
from brain.autotune.schemas import BenchmarkCase
from brain.db.topology import StateDatabase, resolve_db_path
from brain.evals.retrieval.runner import GoldenCase, RetrievalEvalRunner
from brain.environments import (
    CounterEnvironment,
    EnvironmentStore,
    get_fixture_environment,
    replay_episode,
)
from brain.memory import MemoryStore
from brain.obs import DecisionTraceStore, RuntimeObservationStore
from brain.state.db import get_connection

from .models import QualityReplayCase
from .process_contracts import evaluate_process_contracts


@dataclass(frozen=True)
class ReplayExecutionRequest:
    """Execution input for a quality replay adapter."""

    replay_case: QualityReplayCase
    work_db_path: Path
    repo_root: Path = field(default_factory=Path.cwd)

    @property
    def case_id(self) -> str:
        return self.replay_case.case_id

    @property
    def lane(self) -> str:
        return str(self.replay_case.lane or "").strip()

    @property
    def source_kind(self) -> str:
        metadata = self.replay_case.metadata if isinstance(self.replay_case.metadata, dict) else {}
        return str(metadata.get("benchmark_candidate_source_type") or "").strip()

    @property
    def target_suite(self) -> str:
        return str(self.replay_case.target_suite or "").strip()


@dataclass(frozen=True)
class ReplayExecutionResult:
    """Measured result for one quality replay case execution."""

    case_id: str
    adapter: str
    status: str
    passed: bool
    runnable: bool
    score: float = 0.0
    reason: str = ""
    expected: dict[str, Any] = field(default_factory=dict)
    actual: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "adapter": self.adapter,
            "status": self.status,
            "passed": self.passed,
            "runnable": self.runnable,
            "score": self.score,
            "reason": self.reason,
            "expected": self.expected,
            "actual": self.actual,
            "metrics": self.metrics,
            "metadata": self.metadata,
        }


class ReplayAdapter(Protocol):
    """Executable adapter for one replay source kind or target suite."""

    name: str

    def supports(self, request: ReplayExecutionRequest) -> bool:
        """Return True when this adapter can execute ``request``."""

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        """Execute ``request`` and return measured replay evidence."""


class ReplayAdapterRegistry:
    """Ordered registry of replay adapters."""

    def __init__(self, adapters: list[ReplayAdapter] | None = None) -> None:
        self._adapters: list[ReplayAdapter] = []
        for adapter in adapters or []:
            self.register(adapter)

    def register(self, adapter: ReplayAdapter) -> None:
        self._adapters.append(adapter)

    def adapters_for(self, request: ReplayExecutionRequest) -> list[ReplayAdapter]:
        supported: list[ReplayAdapter] = []
        for adapter in self._adapters:
            try:
                if adapter.supports(request):
                    supported.append(adapter)
            except Exception:
                continue
        return supported

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        for adapter in self.adapters_for(request):
            return adapter.execute(request)
        return ReplayExecutionResult(
            case_id=request.case_id,
            adapter="none",
            status="not_runnable",
            passed=False,
            runnable=False,
            reason=(
                "no executable replay adapter for "
                f"target_suite={request.target_suite!r} lane={request.lane!r}"
            ),
            expected={
                "target_suite": request.target_suite,
                "failure_signatures": list(request.replay_case.failure_signatures),
            },
            actual={},
            metrics={"runnable": 0.0},
            metadata={"replay_case": request.replay_case.model_dump(mode="json")},
        )


def execute_replay_case(
    replay_case: QualityReplayCase,
    *,
    work_db_path: Path,
    registry: ReplayAdapterRegistry | None = None,
    repo_root: Path | None = None,
) -> ReplayExecutionResult:
    """Execute ``replay_case`` through the best available adapter."""
    request = ReplayExecutionRequest(
        replay_case=replay_case,
        work_db_path=work_db_path,
        repo_root=repo_root or Path.cwd(),
    )
    return (registry or DEFAULT_REPLAY_ADAPTER_REGISTRY).execute(request)


class RuntimePromptReplayAdapter:
    """Replay a prompt-backed quality case through the runtime prompt evaluator."""

    name = "runtime_prompt"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        replay_case = request.replay_case
        if _has_process_contract_failure(replay_case):
            return False
        if not _is_prompt_replay_target(replay_case):
            return False
        candidate = _benchmark_case_for_replay(
            replay_case,
            work_db_path=request.work_db_path,
            pack="recent_failures",
        )
        return candidate is not None and _has_prompt_assertions(candidate)

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        replay_case = request.replay_case
        candidate = _benchmark_case_for_replay(
            replay_case,
            work_db_path=request.work_db_path,
            pack="recent_failures",
        )
        if candidate is None:
            return _not_runnable(
                replay_case,
                adapter=self.name,
                reason="runtime prompt replay requires a linked benchmark candidate",
            )
        if not _has_prompt_assertions(candidate):
            return _not_runnable(
                replay_case,
                adapter=self.name,
                reason="runtime prompt replay requires executable prompt assertions",
                expected={"benchmark_case": candidate.model_dump(mode="json")},
            )
        try:
            spec = LaneRegistry().get("repl_prompt")
            evaluation = PromptEvaluator().evaluate(
                spec=spec,
                workspace_root=request.repo_root,
                run_id=f"replay-{_safe_run_token(replay_case.case_id)}",
                pack=candidate.pack,
                benchmark_cases=[candidate],
                benchmark_only=True,
            )
        except Exception as exc:  # noqa: BLE001 - replay execution should be captured
            return ReplayExecutionResult(
                case_id=replay_case.case_id,
                adapter=self.name,
                status="failed",
                passed=False,
                runnable=True,
                reason=f"runtime prompt replay raised: {exc}",
                expected={"benchmark_case": candidate.model_dump(mode="json")},
                actual={"error": str(exc)},
                metrics={"runnable": 1.0, "score": 0.0},
                metadata={"benchmark_case_id": candidate.case_id},
            )

        detail = evaluation.case_details[0] if evaluation.case_details else None
        score = float(detail.score if detail is not None else evaluation.primary_metric_value)
        passed = score >= 0.999 and not (detail.error if detail is not None else "")
        actual = {
            "primary_metric_name": evaluation.primary_metric_name,
            "primary_metric_value": evaluation.primary_metric_value,
            "guard_metrics": evaluation.guard_metrics,
            "output_text": detail.output_text if detail is not None else None,
            "tools_used": list(detail.tools_used) if detail is not None else [],
            "case_detail": detail.model_dump(mode="json") if detail is not None else None,
        }
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter=self.name,
            status="passed" if passed else "failed",
            passed=passed,
            runnable=True,
            score=score,
            reason="runtime prompt replay passed"
            if passed
            else "runtime prompt replay failed benchmark assertions",
            expected={"benchmark_case": candidate.model_dump(mode="json")},
            actual=actual,
            metrics={
                "runnable": 1.0,
                "score": score,
                "primary_metric_value": evaluation.primary_metric_value,
            },
            metadata={
                "benchmark_case_id": candidate.case_id,
                "benchmark_candidate_id": candidate.source_candidate_id,
                "pack": candidate.pack,
            },
        )


class RetrievalReplayAdapter:
    """Replay retrieval-backed expected references through local memory FTS."""

    name = "retrieval_replay"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        replay_case = request.replay_case
        candidate = _benchmark_case_for_replay(
            replay_case,
            work_db_path=request.work_db_path,
            pack="recent_failures",
        )
        return candidate is not None and bool(candidate.expected_refs)

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        replay_case = request.replay_case
        candidate = _benchmark_case_for_replay(
            replay_case,
            work_db_path=request.work_db_path,
            pack="recent_failures",
        )
        if candidate is None or not candidate.expected_refs:
            return _not_runnable(
                replay_case,
                adapter=self.name,
                reason="retrieval replay requires expected_refs",
            )
        memory_db_path = resolve_db_path(request.work_db_path, StateDatabase.MEMORY)
        if not memory_db_path.exists():
            return _not_runnable(
                replay_case,
                adapter=self.name,
                reason=f"memory database not found: {memory_db_path}",
                expected={"expected_refs": list(candidate.expected_refs)},
            )
        store = MemoryStore(memory_db_path)

        def search_fn(query: str, top_k: int) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            try:
                for item in store.source_evidence_search_fts(query, top_k=top_k):
                    rows.append(
                        {
                            "id": item.evidence_id,
                            "content": item.content,
                            "source_ref": item.source_ref,
                            "anchor": item.anchor,
                            "score": item.score,
                        }
                    )
            except sqlite3.OperationalError:
                rows = []
            remaining = max(0, top_k - len(rows))
            if remaining:
                try:
                    for item in store.ltm_search_fts(query, top_k=remaining):
                        rows.append(
                            {
                                "id": item.memory_id,
                                "content": item.content,
                                "source": item.source,
                                "score": item.score,
                            }
                        )
                except sqlite3.OperationalError:
                    pass
            return rows[:top_k]

        golden = GoldenCase(
            query=candidate.query,
            relevant_chunk_ids=list(candidate.expected_refs),
            case_id=replay_case.case_id,
        )
        evaluation = RetrievalEvalRunner(search_fn, top_k=10).evaluate(
            [golden],
            provider_label="memory_fts",
        )
        case_result = evaluation.cases[0] if evaluation.cases else None
        score = float(case_result.recall_at_10 if case_result else 0.0)
        passed = score >= 1.0
        actual_refs = [row.get("id") for row in search_fn(candidate.query, 10) if row.get("id")]
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter=self.name,
            status="passed" if passed else "failed",
            passed=passed,
            runnable=True,
            score=score,
            reason="retrieval replay passed"
            if passed
            else "retrieval replay did not recover all expected refs",
            expected={
                "query": candidate.query,
                "expected_refs": list(candidate.expected_refs),
            },
            actual={
                "top_refs": actual_refs,
                "scorecard": evaluation.to_summary(),
            },
            metrics={
                "runnable": 1.0,
                "recall@10": score,
                "n_relevant": case_result.n_relevant if case_result else 0,
            },
            metadata={
                "benchmark_case_id": candidate.case_id,
                "benchmark_candidate_id": candidate.source_candidate_id,
                "memory_db_path": str(memory_db_path),
            },
        )


class EnvironmentEpisodeReplayAdapter:
    name = "environment_episode"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        return _environment_episode_id(request.replay_case) is not None

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        result = _execute_environment_replay(
            request.replay_case,
            work_db_path=request.work_db_path,
        )
        return result or _not_runnable(
            request.replay_case,
            adapter=self.name,
            reason="not an environment replay target",
        )


class DecisionTraceReplayAdapter:
    name = "decision_trace"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        return _is_trace_replay_target(request.replay_case)

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        result = _execute_decision_trace_replay(
            request.replay_case,
            db_path=request.work_db_path,
        )
        return result or _not_runnable(
            request.replay_case,
            adapter=self.name,
            reason="not a decision-trace replay target",
        )


def _not_runnable(
    replay_case: QualityReplayCase,
    *,
    adapter: str,
    reason: str,
    expected: dict[str, Any] | None = None,
) -> ReplayExecutionResult:
    return ReplayExecutionResult(
        case_id=replay_case.case_id,
        adapter=adapter,
        status="not_runnable",
        passed=False,
        runnable=False,
        reason=reason,
        expected=expected
        or {
            "target_suite": replay_case.target_suite,
            "failure_signatures": list(replay_case.failure_signatures),
        },
        actual={},
        metrics={"runnable": 0.0},
    )


def _is_prompt_replay_target(replay_case: QualityReplayCase) -> bool:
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


def _has_process_contract_failure(replay_case: QualityReplayCase) -> bool:
    return any(
        str(signature or "").startswith("process_contract_failed:")
        for signature in replay_case.failure_signatures
    )


def _has_prompt_assertions(case: BenchmarkCase) -> bool:
    return bool(
        case.expected_outputs
        or case.expected_properties
        or case.forbidden_properties
        or case.expected_tools
        or case.allowed_tools
        or case.forbidden_tools
        or case.output_schema
    )


def _benchmark_case_for_replay(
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
    provenance = None
    case_id = f"replay:{replay_case.case_id}"
    if candidate_id:
        case_id = f"replay:{candidate_id}"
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
        provenance=provenance,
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
    except json.JSONDecodeError:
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
    except json.JSONDecodeError:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _optional_str(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _float_value(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _int_in_range(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _safe_run_token(value: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in value)[:80] or "case"


def _execute_decision_trace_replay(
    replay_case: QualityReplayCase,
    *,
    db_path: Path,
) -> ReplayExecutionResult | None:
    if not _is_trace_replay_target(replay_case):
        return None
    trace_id = _trace_id_for_replay(replay_case)
    if not trace_id:
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter="decision_trace",
            status="not_runnable",
            passed=False,
            runnable=False,
            reason="decision-trace replay requires trace_id",
            expected={"target_suite": replay_case.target_suite},
            actual={},
            metrics={"runnable": 0.0, "trace_found": 0.0},
        )
    trace_store = DecisionTraceStore(db_path)
    trace = trace_store.replay(trace_id)
    if trace is None:
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter="decision_trace",
            status="not_runnable",
            passed=False,
            runnable=False,
            reason=f"source decision trace not found: {trace_id}",
            expected={"trace_id": trace_id},
            actual={},
            metrics={"runnable": 0.0, "trace_found": 0.0},
        )
    observation_store = RuntimeObservationStore(db_path)
    events = observation_store.list_events(limit=200, trace_id=trace_id)
    tool_calls = observation_store.list_tool_calls(limit=200, trace_id=trace_id)
    process_contract = evaluate_process_contracts(
        trace=trace,
        events=events,
        tool_calls=tool_calls,
    )

    expected = {
        "trace_id": trace_id,
        "target_suite": replay_case.target_suite,
        "required_status": "completed",
        "failure_signatures": list(replay_case.failure_signatures),
        "process_contract": process_contract.get("contracts", []),
    }
    actual = _trace_actual(trace, process_contract=process_contract)
    metrics = _trace_metrics(trace, process_contract=process_contract)
    blockers = _trace_replay_blockers(
        trace=trace,
        failure_signatures=replay_case.failure_signatures,
        process_contract=process_contract,
    )
    passed = not blockers
    reason = "decision trace replay passed"
    if blockers:
        reason = "decision trace replay failed: " + "; ".join(blockers[:4])
    return ReplayExecutionResult(
        case_id=replay_case.case_id,
        adapter="decision_trace",
        status="passed" if passed else "failed",
        passed=passed,
        runnable=True,
        score=1.0 if passed else 0.0,
        reason=reason,
        expected=expected,
        actual=actual,
        metrics=metrics,
        metadata={
            "trace_id": trace_id,
            "route": replay_case.route,
            "lane": replay_case.lane,
            "source_status": trace.get("status"),
        },
    )


def _execute_environment_replay(
    replay_case: QualityReplayCase,
    *,
    work_db_path: Path,
) -> ReplayExecutionResult | None:
    episode_id = _environment_episode_id(replay_case)
    if not episode_id:
        return None
    store = EnvironmentStore(work_db_path)
    episode = store.get_episode(episode_id, include_steps=True)
    if episode is None:
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter="environment_episode",
            status="not_runnable",
            passed=False,
            runnable=False,
            reason=f"source environment episode not found: {episode_id}",
            expected={"source_episode_id": episode_id},
            actual={},
            metrics={"runnable": 0.0},
        )
    try:
        environment = _environment_for_episode(episode)
        replay = replay_episode(
            episode,
            environment,
            reset_options=_reset_options_for_quality_replay(episode),
        )
    except Exception as exc:  # noqa: BLE001 - replay execution should be captured as evidence
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter="environment_episode",
            status="failed",
            passed=False,
            runnable=True,
            reason=f"environment replay raised: {exc}",
            expected={"source_episode_id": episode_id, "env_id": episode.env_id},
            actual={"error": str(exc)},
            metrics={"runnable": 1.0, "score": 0.0},
        )

    min_score = _environment_min_score(replay_case)
    passed = bool(
        replay.matched
        and replay.replay_status == "completed"
        and float(replay.replay_normalized_reward) >= min_score
    )
    reason = "environment replay passed"
    if not passed:
        if replay.mismatches:
            reason = "environment replay mismatched source episode"
        elif replay.replay_status != "completed":
            reason = f"environment replay ended with status={replay.replay_status}"
        else:
            reason = (
                "environment replay reward below threshold: "
                f"{replay.replay_normalized_reward:.3f} < {min_score:.3f}"
            )
    return ReplayExecutionResult(
        case_id=replay_case.case_id,
        adapter="environment_episode",
        status="passed" if passed else "failed",
        passed=passed,
        runnable=True,
        score=float(replay.replay_normalized_reward),
        reason=reason,
        expected={
            "source_episode_id": episode_id,
            "env_id": episode.env_id,
            "required_status": "completed",
            "min_normalized_reward": min_score,
        },
        actual=replay.model_dump(mode="json"),
        metrics={
            "runnable": 1.0,
            "matched": 1.0 if replay.matched else 0.0,
            "steps_replayed": replay.steps_replayed,
            "original_normalized_reward": replay.original_normalized_reward,
            "replay_normalized_reward": replay.replay_normalized_reward,
        },
        metadata={
            "source_episode_id": episode_id,
            "env_id": episode.env_id,
            "task_id": episode.task.task_id if episode.task else None,
        },
    )


def _environment_for_episode(episode: Any) -> Any:
    if episode.env_id == "counter" and episode.status == "truncated" and episode.steps:
        return CounterEnvironment(max_steps=max(1, len(episode.steps)))
    return get_fixture_environment(episode.env_id)


def _reset_options_for_quality_replay(episode: Any) -> dict[str, Any] | None:
    if episode.env_id != "counter" or episode.initial_observation is None:
        return None
    payload = episode.initial_observation.payload
    return {
        "start": int(payload.get("count", 0)),
        "target": int(payload.get("target", 3)),
    }


def _environment_episode_id(replay_case: QualityReplayCase) -> str | None:
    if not replay_case.target_suite.startswith("internal_replay:environment_"):
        return None
    source_metadata = replay_case.metadata.get("source_metadata")
    if not isinstance(source_metadata, dict):
        source_metadata = {}
    for payload in (replay_case.metadata, source_metadata):
        for key in (
            "latest_failed_episode_id",
            "latest_episode_id",
            "source_episode_id",
            "episode_id",
        ):
            value = str(payload.get(key) or "").strip()
            if value:
                return value
    return None


def _environment_min_score(replay_case: QualityReplayCase) -> float:
    source_metadata = replay_case.metadata.get("source_metadata")
    values: list[Any] = [replay_case.metadata.get("score_threshold")]
    if isinstance(source_metadata, dict):
        values.append(source_metadata.get("score_threshold"))
    for value in values:
        try:
            score = float(value)
        except (TypeError, ValueError):
            continue
        return max(0.0, min(1.0, score))
    return 1.0


def _is_trace_replay_target(replay_case: QualityReplayCase) -> bool:
    suffix = (
        replay_case.target_suite.split(":", 1)[1]
        if ":" in replay_case.target_suite
        else replay_case.target_suite
    )
    route = str(replay_case.route or "").strip()
    lane = str(replay_case.lane or "").strip()
    return bool(
        replay_case.target_suite.startswith("internal_replay:")
        and (suffix in {"repl_prompt", "chat", "prompt"} or route or lane == "repl_prompt")
    )


def _trace_id_for_replay(replay_case: QualityReplayCase) -> str | None:
    source_metadata = replay_case.metadata.get("source_metadata")
    if not isinstance(source_metadata, dict):
        source_metadata = {}
    for payload in (replay_case.metadata, source_metadata):
        for key in ("trace_id", "source_trace_id"):
            value = str(payload.get(key) or "").strip()
            if value:
                return value
    return str(replay_case.trace_id or "").strip() or None


def _trace_actual(
    trace: dict[str, Any],
    *,
    process_contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    response = trace.get("response") if isinstance(trace.get("response"), dict) else {}
    manifests = trace.get("manifests") if isinstance(trace.get("manifests"), dict) else {}
    metadata = trace.get("metadata") if isinstance(trace.get("metadata"), dict) else {}
    return {
        "trace_id": trace.get("trace_id"),
        "request_id": trace.get("request_id"),
        "task_graph_id": trace.get("task_graph_id"),
        "session_id": trace.get("session_id"),
        "status": trace.get("status"),
        "goal": trace.get("goal"),
        "latency_ms": trace.get("latency_ms"),
        "route": metadata.get("route"),
        "decision_summary": metadata.get("decision_summary"),
        "plan": list(trace.get("plan") or []),
        "tool_calls": list(trace.get("tool_calls") or []),
        "step_results": list(response.get("step_results") or []),
        "error": response.get("error"),
        "manifest_counts": {
            "policy": len(manifests.get("policy_manifest") or []),
            "tools": len(manifests.get("tool_manifest") or []),
            "evidence": len(manifests.get("evidence_manifest") or []),
        },
        "process_contract": process_contract or {},
    }


def _trace_metrics(
    trace: dict[str, Any],
    *,
    process_contract: dict[str, Any] | None = None,
) -> dict[str, float]:
    response = trace.get("response") if isinstance(trace.get("response"), dict) else {}
    status = str(trace.get("status") or "unknown")
    process_score = process_contract.get("score") if isinstance(process_contract, dict) else None
    return {
        "runnable": 1.0,
        "trace_found": 1.0,
        "completed": 1.0 if status == "completed" else 0.0,
        "failed": 1.0 if status in {"failed", "blocked", "error"} else 0.0,
        "plan_step_count": float(len(trace.get("plan") or [])),
        "tool_call_count": float(len(trace.get("tool_calls") or [])),
        "step_result_count": float(len(response.get("step_results") or [])),
        "process_contract_score": float(process_score) if process_score is not None else 1.0,
    }


def _trace_replay_blockers(
    *,
    trace: dict[str, Any],
    failure_signatures: list[str],
    process_contract: dict[str, Any],
) -> list[str]:
    blockers: list[str] = []
    status = str(trace.get("status") or "unknown")
    if status != "completed":
        blockers.append(f"status:{status}")
    response = trace.get("response") if isinstance(trace.get("response"), dict) else {}
    if response.get("error"):
        blockers.append("error_present")
    for signature in failure_signatures:
        text = str(signature or "").strip()
        if text.startswith("status:") and text != "status:completed":
            blockers.append(f"failure_signature:{text}")
        elif text in {"failure_rate", "blocked_rate"}:
            blockers.append(f"failure_signature:{text}")
        elif text.startswith("process_contract_failed:"):
            blockers.append(f"failure_signature:{text}")
    if process_contract.get("status") == "failed":
        for contract_id in process_contract.get("failed_contract_ids") or ["unknown"]:
            blockers.append(f"process_contract_failed:{contract_id}")
    return sorted(dict.fromkeys(blockers))


DEFAULT_REPLAY_ADAPTER_REGISTRY = ReplayAdapterRegistry(
    [
        RuntimePromptReplayAdapter(),
        RetrievalReplayAdapter(),
        EnvironmentEpisodeReplayAdapter(),
        DecisionTraceReplayAdapter(),
    ]
)


__all__ = [
    "DEFAULT_REPLAY_ADAPTER_REGISTRY",
    "ReplayAdapter",
    "ReplayAdapterRegistry",
    "ReplayExecutionRequest",
    "ReplayExecutionResult",
    "execute_replay_case",
]
