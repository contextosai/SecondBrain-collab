"""Prompt-backed quality replay adapter."""

from __future__ import annotations

from brain.autotune.evaluators.prompts import PromptEvaluator
from brain.autotune.registry import LaneRegistry

from .replay_benchmark_cases import (
    benchmark_case_for_replay,
    has_process_contract_failure,
    has_prompt_assertions,
    is_prompt_replay_target,
)
from .replay_core import ReplayExecutionRequest, ReplayExecutionResult, not_runnable, safe_run_token


class RuntimePromptReplayAdapter:
    """Replay a prompt-backed quality case through the runtime prompt evaluator."""

    name = "runtime_prompt"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        replay_case = request.replay_case
        if has_process_contract_failure(replay_case):
            return False
        if not is_prompt_replay_target(replay_case):
            return False
        candidate = benchmark_case_for_replay(
            replay_case,
            work_db_path=request.work_db_path,
            pack="recent_failures",
        )
        return candidate is not None and has_prompt_assertions(candidate)

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        replay_case = request.replay_case
        candidate = benchmark_case_for_replay(
            replay_case,
            work_db_path=request.work_db_path,
            pack="recent_failures",
        )
        if candidate is None:
            return not_runnable(
                replay_case,
                adapter=self.name,
                reason="runtime prompt replay requires a linked benchmark candidate",
            )
        if not has_prompt_assertions(candidate):
            return not_runnable(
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
                run_id=f"replay-{safe_run_token(replay_case.case_id)}",
                pack=candidate.pack,
                benchmark_cases=[candidate],
                benchmark_only=True,
            )
        except Exception as exc:  # noqa: BLE001 - replay execution should be captured  # silent-ok: fail-soft, surface via metric/log elsewhere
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
