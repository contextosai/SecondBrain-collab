"""Core orchestration loop for constrained autotune runs."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.antahkarana.builder import build_stack
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.contracts import Impulse, LayerID
from brain.autotune.benchmarks import BenchmarkManager
from brain.autotune.ensemble import evaluate_ensemble
from brain.autotune.experience import HarnessExperienceStore
from brain.autotune.gitops import DiffStats, GitOps
from brain.autotune.health import LaneHealthManager
from brain.autotune.ideas import IdeaMemory
from brain.autotune.kernel_agent_mutations import KernelAgentPromptMutationStrategy
from brain.autotune.mutation import (
    AntahkaranaTuningMutationStrategy,
    AutoDataTuningMutationStrategy,
    ConfigMutationStrategy,
    PromptMutationStrategy,
    SuperpowerWorkerPolicyMutationStrategy,
)
from brain.autotune.policies import (
    enforce_mutable_paths,
    is_mutable_path,
    summarize_diff,
    validate_lane_spec,
)
from brain.autotune.promotion_gate import evaluate_promotion_gate
from brain.autotune.registry import LaneRegistry
from brain.autotune.schemas import (
    CandidateRun,
    ChangeSummary,
    ConfirmationAttempt,
    ConfirmationResult,
    EvaluationResult,
    IdeaRecord,
    LaneSpec,
    LaneState,
    LaneValidationResult,
    MutationProposal,
    PromotionBundle,
    RunBatchResult,
)
from brain.autotune.scientific_evidence import build_scientific_evidence
from brain.autotune.store import AutotuneStore
from brain.autotune.worktrees import ManagedWorkspace, WorktreeManager


class AutotuneRunner:
    """Run bounded optimization attempts against frozen evaluators."""

    def __init__(
        self,
        *,
        repo_root: Path,
        registry: LaneRegistry,
        store: AutotuneStore,
        global_parallel_limit: int = 4,
        antahkarana_config: AntahkaranaConfig | None = None,
        kernel_ctx: Any = None,
        llm_provider: Any = None,
    ):
        self.repo_root = Path(repo_root).resolve()
        self.registry = registry
        self.store = store
        self.gitops = GitOps(self.repo_root)
        self.worktrees = WorktreeManager(
            gitops=self.gitops, store=self.store, global_limit=global_parallel_limit
        )
        self.idea_memory = IdeaMemory(self.store)
        self.benchmarks = BenchmarkManager(self.store)
        self.health = LaneHealthManager(self.store)
        self.antahkarana_config = antahkarana_config or AntahkaranaConfig()
        self.kernel_ctx = kernel_ctx
        self._explicit_llm_provider = llm_provider
        self._llm_provider_resolved = llm_provider is not None
        self._llm_provider: Any = llm_provider
        self.antahkarana = build_stack(db_path=self.store.db_path, config=self.antahkarana_config)
        prana = self.antahkarana.get_handler(LayerID.PRANA)
        if prana is not None and hasattr(prana, "set_kernel_context"):
            prana.set_kernel_context(kernel_ctx)

    def _resolve_llm_provider(self) -> Any:
        """Lazily resolve a default LLM provider from settings.

        Returns None if no provider can be constructed; callers must tolerate that.
        """
        if self._llm_provider_resolved:
            return self._llm_provider
        self._llm_provider_resolved = True
        if self.kernel_ctx is not None:
            ctx_provider = getattr(self.kernel_ctx, "llm_provider", None) or getattr(
                self.kernel_ctx, "provider", None
            )
            if ctx_provider is not None:
                self._llm_provider = ctx_provider
                return self._llm_provider
        try:
            from brain.config import get_settings
            from brain.providers import make_provider

            settings = get_settings()
            chat = getattr(settings, "chat", None)
            name = getattr(chat, "default_provider", None) if chat is not None else None
            if not name:
                providers = getattr(getattr(settings, "resilience", None), "providers", None)
                if providers:
                    name = providers[0]
            if name:
                self._llm_provider = make_provider(str(name), None)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            self._llm_provider = None
        return self._llm_provider

    def validate(self, lane: str) -> LaneValidationResult:
        spec = self.registry.get(lane)
        return validate_lane_spec(
            spec=spec,
            repo_root=self.repo_root,
            evaluator_exists=self.registry.evaluator_exists(spec.evaluator),
            git_root=self.gitops.git_root(),
            clean_worktree=self.gitops.is_clean() if self.gitops.git_root() else None,
        )

    def bench(self, lane: str, *, pack: str = "core") -> CandidateRun:
        spec = self.registry.get(lane)
        validation = self.validate(lane)
        if not validation.ok:
            raise RuntimeError("; ".join(validation.issues))
        evaluator = self.registry.evaluator_for(spec)
        benchmark_cases = self.store.list_benchmark_cases(lane=lane, packs=[pack], active_only=True)
        result = evaluator.evaluate(
            spec=spec,
            workspace_root=self.repo_root,
            run_id="bench",
            pack=pack,
            benchmark_cases=benchmark_cases,
        )
        return CandidateRun(
            run_id="bench",
            lane=lane,
            status="kept",
            parent_commit=self.gitops.current_commit(),
            candidate_commit=self.gitops.current_commit(),
            primary_metric_name=result.primary_metric_name,
            primary_metric_value=result.primary_metric_value,
            guard_metrics=result.guard_metrics,
            idea_summary="bench-only evaluation",
            duration_sec=0.0,
            pack=pack,
            metadata=result.metadata,
        )

    def run(
        self,
        *,
        lane: str,
        attempts_override: int | None = None,
        dry_run: bool = False,
        resume: bool = False,
        idea: str | None = None,
        parallel_override: int | None = None,
        pack: str = "core",
        session_id: str | None = None,
        ignore_pause: bool = False,
        run_context: dict[str, Any] | None = None,
    ) -> RunBatchResult:
        spec = self.registry.get(lane)
        validation = self.validate(lane)
        if not validation.ok:
            raise RuntimeError("; ".join(validation.issues))
        if not spec.enabled:
            raise RuntimeError(f"lane {lane!r} is disabled")
        self.health.ensure_runnable(spec, ignore_pause=ignore_pause)
        self.worktrees.recover_leaked_worktrees()

        if not dry_run:
            self.gitops.ensure_clean()

        state = self.store.get_lane_state(lane) or LaneState(lane=lane)
        base_ref = (
            state.accepted_commit
            if resume and state.accepted_commit
            else self.gitops.current_commit()
        )
        attempts_limit = attempts_override or spec.budget.max_attempts
        parallel = min(
            parallel_override or spec.max_parallel_workers,
            spec.max_parallel_workers,
            attempts_limit,
        )
        parallel = max(parallel, 1)
        initial_base_ref = base_ref
        started = time.perf_counter()
        runs: list[CandidateRun] = []

        with ThreadPoolExecutor(
            max_workers=parallel, thread_name_prefix=f"autotune-{lane}"
        ) as executor:
            futures = []
            for attempt_index in range(attempts_limit):
                if time.perf_counter() - started >= spec.budget.wall_clock_sec:
                    break
                # When no explicit idea-text is supplied, pull the next
                # proposed IdeaRecord for the lane so karma-driven
                # mutation targets (idea.target_files) actually reach
                # ``_mutation_context``. Previously this path always
                # passed ``idea_record=None`` so target_files written by
                # ``propose_idea_from_karma`` were orphaned and the
                # mutator had no idea what to edit.
                idea_record_for_attempt: IdeaRecord | None = None
                if idea is None:
                    try:
                        idea_record_for_attempt = self.idea_memory.next_for_lane(lane)
                    except Exception:  # noqa: BLE001 — never block on idea memory  # silent-ok: fail-soft, surface via metric/log elsewhere
                        idea_record_for_attempt = None
                futures.append(
                    executor.submit(
                        self._execute_attempt,
                        spec=spec,
                        base_ref=base_ref,
                        attempt_index=attempt_index,
                        dry_run=dry_run,
                        pack=pack,
                        session_id=session_id,
                        explicit_idea=idea,
                        idea_record=idea_record_for_attempt,
                        worker_id=f"w{(attempt_index % parallel) + 1}",
                        run_context=run_context,
                    )
                )
            for future in as_completed(futures):
                run = future.result()
                if run is None:
                    continue
                artifact_path = self.store.write_run_artifact(run)
                run.artifact_path = str(artifact_path)
                self.store.save_run(run)
                if run.judge_summary:
                    self.store.save_judge_results(
                        run_id=run.run_id, lane=run.lane, judges=[run.judge_summary]
                    )
                self.health.record_run(spec=spec, run=run)
                self._update_idea_memory(run)
                if run.status == "kept":
                    self._save_promotion_bundle(
                        spec=spec, run=run, session_id=session_id, pack=run.pack or pack
                    )
                runs.append(run)

        runs.sort(key=lambda item: item.started_at)
        for run in runs:
            state.last_run_id = run.run_id
            if state.baseline_primary_value is None and run.baseline_primary_value is not None:
                state.baseline_primary_value = run.baseline_primary_value
        best_kept = _best_run(spec=spec, runs=[run for run in runs if run.status == "kept"])
        prior_best = state.best_primary_value
        if best_kept is not None:
            state.accepted_commit = best_kept.candidate_commit
            state.accepted_branch = best_kept.candidate_branch
            state.best_run_id = best_kept.run_id
            state.best_primary_value = best_kept.primary_metric_value
            if (
                best_kept.primary_metric_value is not None
                and best_kept.primary_metric_value != prior_best
            ):
                self.health.invalidate_dependents(changed_lane=lane, all_specs=self.registry.list())
        state.updated_at = datetime.now(timezone.utc)
        self.store.save_lane_state(state)
        report = self.store.build_report(lane=lane, last=max(len(runs), 1))
        return RunBatchResult(
            lane=lane,
            base_ref=initial_base_ref,
            attempts_requested=attempts_limit,
            attempts_completed=len(runs),
            best_run_id=report.best_run_id,
            best_primary_value=report.best_primary_value,
            session_id=session_id,
            runs=runs,
        )

    def _execute_attempt(
        self,
        *,
        spec: LaneSpec,
        base_ref: str,
        attempt_index: int,
        dry_run: bool,
        pack: str,
        session_id: str | None,
        explicit_idea: str | None,
        idea_record: IdeaRecord | None,
        worker_id: str,
        run_context: dict[str, Any] | None = None,
    ) -> CandidateRun | None:
        run_id = _run_id(spec.name, attempt_index)
        run_started = datetime.now(timezone.utc)
        attempt_started = time.perf_counter()
        trace_id = _trace_id(run_id)
        managed: ManagedWorkspace | None = None
        mutation = _mutation_strategy(spec)
        evaluator = self.registry.evaluator_for(spec)
        idea_text = explicit_idea or (idea_record.hypothesis if idea_record else None)
        effective_pack = self._effective_pack(spec=spec, requested_pack=pack)
        managed: ManagedWorkspace | None = None
        supervision = self._supervise_attempt(
            spec=spec,
            requested_pack=pack,
            effective_pack=effective_pack,
            trace_id=trace_id,
            idea_text=idea_text,
        )
        if not supervision["allowed"]:
            return self._blocked_run(
                spec=spec,
                run_id=run_id,
                trace_id=trace_id,
                run_started=run_started,
                attempt_started=attempt_started,
                base_ref=base_ref,
                idea_text=idea_text,
                session_id=session_id,
                idea_record=idea_record,
                worker_id=worker_id,
                pack=effective_pack,
                blocked_stage=str(supervision.get("blocked_stage") or "prana"),
                blocked_reason=str(supervision.get("blocked_reason") or "blocked by supervision"),
                cognitive_summary=supervision,
                run_context=run_context,
            )

        try:
            managed = self.worktrees.prepare_workspace(
                lane=spec.name,
                run_id=run_id,
                base_ref=base_ref,
                dry_run=dry_run,
                lane_limit=spec.max_parallel_workers,
                session_id=session_id,
                worker_id=worker_id,
            )
            benchmark_cases = self.store.list_benchmark_cases(
                lane=spec.name,
                packs=[effective_pack],
                active_only=True,
            )
            baseline_eval = evaluator.evaluate(
                spec=spec,
                workspace_root=managed.workspace.path,
                run_id=f"{run_id}-baseline",
                pack=effective_pack,
                benchmark_cases=benchmark_cases,
            )
            mutation_context = self._mutation_context(
                spec=spec,
                pack=pack,
                effective_pack=effective_pack,
                baseline_eval=baseline_eval,
                idea_text=idea_text,
                trace_id=trace_id,
                idea_record=idea_record,
            )
            proposal = mutation.propose_mutation(
                spec=spec,
                workspace_root=managed.workspace.path,
                attempt_index=attempt_index,
                idea=idea_text,
                context=mutation_context,
            )
            proposal_review = self._review_proposal(
                spec=spec,
                proposal=proposal,
                trace_id=trace_id,
                supervision=supervision,
                mutation_context=mutation_context,
            )
            if not proposal_review["allowed"]:
                return self._blocked_run(
                    spec=spec,
                    run_id=run_id,
                    trace_id=trace_id,
                    run_started=run_started,
                    attempt_started=attempt_started,
                    base_ref=managed.workspace.base_ref,
                    idea_text=idea_text,
                    session_id=session_id,
                    idea_record=idea_record,
                    worker_id=worker_id,
                    pack=effective_pack,
                    blocked_stage="viveka",
                    blocked_reason=str(proposal_review.get("blocked_reason") or "proposal blocked"),
                    cognitive_summary={
                        **supervision,
                        "proposal_review": proposal_review,
                    },
                    worktree_path=str(managed.workspace.path),
                    worktree_branch=managed.workspace.branch,
                    run_context=run_context,
                )
            changed_files = mutation.apply_mutation(
                proposal=proposal, workspace_root=managed.workspace.path
            )
            paths_allowed = enforce_mutable_paths(
                repo_root=managed.workspace.path,
                spec=spec,
                files=changed_files,
            )
            candidate_commit = self.gitops.commit_workspace(
                managed.workspace,
                message=f"autotune({spec.name}): {proposal.summary}",
            )
            evaluation = evaluator.evaluate(
                spec=spec,
                workspace_root=managed.workspace.path,
                run_id=run_id,
                pack=effective_pack,
                benchmark_cases=benchmark_cases,
            )
            diff_stats = self.gitops.collect_diff(workspace=managed.workspace, files=changed_files)
            ensemble, ensemble_metrics = evaluate_ensemble(
                spec=spec,
                baseline=baseline_eval,
                candidate=evaluation,
                files_touched=diff_stats.files_touched,
                lines_added=diff_stats.lines_added,
                paths_allowed=paths_allowed,
            )
            confirmation_result = ConfirmationResult(triggered=False, status="not_required")
            failure_class = None if ensemble.accepted else "benchmark_regression"
            if ensemble.accepted:
                confirmation_basis = self._should_confirm(
                    spec=spec,
                    ensemble=ensemble,
                    lines_added=diff_stats.lines_added,
                    files_touched=diff_stats.files_touched,
                )
                if confirmation_basis is not None:
                    confirmation_result = ConfirmationResult(
                        triggered=True,
                        policy=spec.confirmation_policy,
                        status="skipped",
                        basis=confirmation_basis,
                    )
                    self.store.save_run(
                        self._build_intermediate_run(
                            spec=spec,
                            run_id=run_id,
                            run_started=run_started,
                            managed=managed,
                            evaluation=evaluation,
                            baseline_eval=baseline_eval,
                            ensemble=ensemble,
                            proposal=proposal,
                            diff_stats=diff_stats,
                            session_id=session_id,
                            idea_record=idea_record,
                            pack=effective_pack,
                            worker_id=worker_id,
                            status="provisional_win",
                            confirmation_result=confirmation_result,
                            trace_id=trace_id,
                            cognitive_summary={
                                **supervision,
                                "proposal_review": proposal_review,
                            },
                            run_context=run_context,
                        )
                    )
                    ensemble, evaluation, confirmation_result = self._confirm_candidate(
                        spec=spec,
                        workspace=managed,
                        baseline=baseline_eval,
                        candidate=evaluation,
                        ensemble=ensemble,
                        benchmark_cases=benchmark_cases,
                        run_id=run_id,
                        diff_stats=diff_stats,
                        confirmation_result=confirmation_result,
                        target_confirmation_pack=_target_confirmation_pack(run_context),
                    )
                    if not ensemble.accepted:
                        failure_class = "nondeterminism_detected"
            status = "kept" if ensemble.accepted else "reverted"
            candidate_branch = None
            if ensemble.accepted and not dry_run:
                candidate_branch = self.gitops.branch_name(lane=spec.name, run_id=run_id)
                self.gitops.create_branch(branch_name=candidate_branch, commit=candidate_commit)
            cognitive_summary = self._complete_cognitive_summary(
                spec=spec,
                run_id=run_id,
                trace_id=trace_id,
                supervision=supervision,
                proposal_review=proposal_review,
                evaluation=evaluation,
                ensemble=ensemble,
                effective_pack=effective_pack,
                requested_pack=pack,
                idea_text=idea_text,
            )
            metadata = dict(evaluation.metadata)
            metadata["scientific_evidence"] = build_scientific_evidence(
                spec=spec,
                baseline=baseline_eval,
                candidate=evaluation,
            )
            metadata["status_history"] = (
                ["pending", "provisional_win", "confirmation_running", status]
                if confirmation_result.triggered
                else ["pending", status]
            )
            metadata["confirmation_required"] = confirmation_result.triggered
            metadata.setdefault("mutation_strategy", proposal.strategy)
            metadata.setdefault("proposal", proposal.model_dump(mode="json"))
            metadata["requested_pack"] = pack
            metadata["effective_pack"] = effective_pack
            metadata["trace_id"] = trace_id
            if run_context:
                metadata["run_context"] = dict(run_context)
                metadata.update(run_context)
            metadata.update(ensemble_metrics)
            run = CandidateRun(
                run_id=run_id,
                lane=spec.name,
                started_at=run_started,
                finished_at=datetime.now(timezone.utc),
                status=status,
                parent_commit=managed.workspace.base_ref,
                candidate_commit=candidate_commit,
                candidate_branch=candidate_branch,
                primary_metric_name=evaluation.primary_metric_name,
                primary_metric_value=evaluation.primary_metric_value,
                guard_metrics={**evaluation.guard_metrics, **ensemble_metrics},
                idea_summary=proposal.summary
                if explicit_idea is None
                else f"{proposal.summary} | user_idea={explicit_idea}",
                diff_summary=summarize_diff(
                    files_touched=diff_stats.files_touched,
                    lines_added=diff_stats.lines_added,
                    lines_removed=diff_stats.lines_removed,
                ),
                diff_text=diff_stats.diff_text,
                files_touched=diff_stats.files_touched,
                lines_added=diff_stats.lines_added,
                lines_removed=diff_stats.lines_removed,
                token_usage=_token_usage(evaluation.metadata),
                model=evaluation.metadata.get("model")
                if isinstance(evaluation.metadata.get("model"), str)
                else None,
                duration_sec=round(time.perf_counter() - attempt_started, 3),
                failure_reason="; ".join(ensemble.reasons) if not ensemble.accepted else None,
                failure_class=failure_class,
                baseline_primary_value=baseline_eval.primary_metric_value,
                raw_primary_gain=_judge_metric(ensemble, "metric", "raw_primary_gain"),
                effective_primary_gain=_judge_metric(ensemble, "metric", "effective_primary_gain"),
                complexity_penalty=_judge_metric(ensemble, "metric", "complexity_penalty"),
                session_id=session_id,
                idea_id=idea_record.idea_id if idea_record else None,
                pack=effective_pack,
                worker_id=worker_id,
                worktree_path=str(managed.workspace.path),
                worktree_branch=managed.workspace.branch,
                judge_summary=ensemble,
                confirmation_result=confirmation_result,
                change_summary=_change_summary(proposal=proposal, diff_stats=diff_stats),
                trace_id=trace_id,
                cognitive_summary=cognitive_summary,
                metadata=metadata,
            )
            self._write_experience(
                run=run,
                spec=spec,
                workspace_root=managed.workspace.path,
                baseline_eval=baseline_eval,
                candidate_eval=evaluation,
                proposal=proposal,
                mutation_context=mutation_context,
            )
            self._record_cognitive_outcome(run=run, spec=spec)
            return run
        except IndexError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            parent_commit = managed.workspace.base_ref if managed is not None else base_ref
            failed_run = CandidateRun(
                run_id=run_id,
                lane=spec.name,
                started_at=run_started,
                finished_at=datetime.now(timezone.utc),
                status="failed",
                parent_commit=parent_commit,
                candidate_commit=f"failed:{parent_commit}",
                primary_metric_name=spec.metric.primary,
                primary_metric_value=None,
                guard_metrics={},
                idea_summary=idea_text or "autotune candidate",
                diff_summary=[],
                files_touched=[],
                lines_added=0,
                lines_removed=0,
                duration_sec=round(time.perf_counter() - attempt_started, 3),
                failure_reason=str(exc),
                failure_class=_classify_failure(exc),
                session_id=session_id,
                idea_id=idea_record.idea_id if idea_record else None,
                pack=effective_pack,
                worker_id=worker_id,
                worktree_path=str(managed.workspace.path) if managed is not None else None,
                worktree_branch=managed.workspace.branch if managed is not None else None,
                trace_id=trace_id,
                cognitive_summary={
                    **supervision,
                    "error": str(exc),
                },
            )
            self._write_experience(
                run=failed_run,
                spec=spec,
                workspace_root=managed.workspace.path if managed is not None else None,
            )
            self._record_cognitive_outcome(run=failed_run, spec=spec)
            return failed_run
        finally:
            if managed is not None:
                self.worktrees.cleanup_workspace(managed)

    def _confirm_candidate(
        self,
        *,
        spec: LaneSpec,
        workspace: ManagedWorkspace,
        baseline: EvaluationResult,
        candidate: EvaluationResult,
        ensemble: object,
        benchmark_cases: list[object],
        run_id: str,
        diff_stats: DiffStats,
        confirmation_result: ConfirmationResult,
        target_confirmation_pack: str | None = None,
    ) -> tuple[object, EvaluationResult, ConfirmationResult]:
        policy = spec.confirmation_policy
        if policy is None or policy.mode == "none":
            return ensemble, candidate, confirmation_result
        evaluator = self.registry.evaluator_for(spec)
        mode = _confirmation_mode(policy.mode)
        rerun_count = policy.rerun_count if mode in {"rerun", "hybrid"} else 1
        attempts: list[ConfirmationAttempt] = []
        working_candidate = candidate

        self.store.save_run(
            self._build_intermediate_run(
                spec=spec,
                run_id=run_id,
                run_started=datetime.now(timezone.utc),
                managed=workspace,
                evaluation=candidate,
                baseline_eval=baseline,
                ensemble=ensemble,
                proposal=None,
                diff_stats=diff_stats,
                session_id=None,
                idea_record=None,
                pack=target_confirmation_pack
                or policy.expanded_pack_name
                or policy.pack
                or "regression",
                worker_id=workspace.lease.worker_id or "",
                status="confirmation_running",
                confirmation_result=confirmation_result,
                trace_id=candidate.metadata.get("trace_id")
                if isinstance(candidate.metadata, dict)
                else None,
            )
        )

        for attempt_index in range(rerun_count):
            confirm_pack = _confirmation_pack(
                mode=mode,
                initial_pack=candidate.metadata.get("pack")
                if isinstance(candidate.metadata, dict)
                else None,
                fallback_pack=target_confirmation_pack or policy.expanded_pack_name or policy.pack,
            )
            confirm_cases = self.store.list_benchmark_cases(
                lane=spec.name, packs=[confirm_pack], active_only=True
            )
            baseline_for_pack = baseline
            if mode in {"expanded_pack", "pairwise", "hybrid"}:
                baseline_pack = (
                    baseline.metadata.get("pack") if isinstance(baseline.metadata, dict) else None
                )
                # Reuse the original baseline when confirmation stays on the same
                # benchmark pack. Re-evaluating "baseline" on the mutated workspace
                # collapses the measured gain to zero and can incorrectly reject a
                # genuinely better candidate.
                if confirm_pack != baseline_pack:
                    baseline_for_pack = evaluator.evaluate(
                        spec=spec,
                        workspace_root=workspace.workspace.path,
                        run_id=f"{run_id}-baseline-confirm-{attempt_index + 1}",
                        pack=confirm_pack,
                        benchmark_cases=confirm_cases,
                    )
            confirmation = evaluator.evaluate(
                spec=spec,
                workspace_root=workspace.workspace.path,
                run_id=f"{run_id}-confirm-{attempt_index + 1}",
                pack=confirm_pack,
                benchmark_cases=confirm_cases,
            )
            confirmed, _ = evaluate_ensemble(
                spec=spec,
                baseline=baseline_for_pack,
                candidate=confirmation,
                files_touched=[],
                lines_added=0,
                paths_allowed=True,
            )
            passed = bool(getattr(confirmed, "accepted", False))
            if passed and mode in {"pairwise", "hybrid"}:
                pairwise = next(
                    (judge for judge in confirmed.judges if judge.judge == "pairwise"), None
                )
                if pairwise is not None:
                    passed = pairwise.status == "pass"
            if (
                passed
                and policy.require_same_or_better_on_confirmation
                and confirmation.primary_metric_value + 1e-9 < candidate.primary_metric_value
            ):
                passed = False
                confirmed = confirmed.model_copy(
                    update={
                        "accepted": False,
                        "reasons": [
                            "confirmation metric dropped below provisional result",
                            *confirmed.reasons,
                        ],
                    }
                )
            attempt = ConfirmationAttempt(
                attempt_id=f"{run_id}-c{attempt_index + 1}",
                run_id=run_id,
                lane=spec.name,
                mode=mode,
                pack=confirm_pack,
                started_at=datetime.now(timezone.utc),
                finished_at=datetime.now(timezone.utc),
                status="passed" if passed else "failed",
                primary_metric_value=confirmation.primary_metric_value,
                guard_metrics=confirmation.guard_metrics,
                judge_summary=confirmed,
                reason="; ".join(confirmed.reasons),
                metadata={"attempt_index": attempt_index + 1},
            )
            self.store.save_confirmation_attempt(attempt)
            attempts.append(attempt)
            working_candidate = confirmation
            if not passed:
                return (
                    confirmed.model_copy(
                        update={
                            "accepted": False,
                            "reasons": [
                                f"confirmation failed on pack={confirm_pack}",
                                *confirmed.reasons,
                            ],
                        }
                    ),
                    confirmation,
                    confirmation_result.model_copy(
                        update={
                            "status": "failed",
                            "consistent": False,
                            "attempts": attempts,
                            "final_metric_value": confirmation.primary_metric_value,
                            "final_guard_metrics": confirmation.guard_metrics,
                            "reasons": [
                                f"confirmation failed on pack={confirm_pack}",
                                *confirmed.reasons,
                            ],
                        }
                    ),
                )
        return (
            ensemble,
            working_candidate,
            confirmation_result.model_copy(
                update={
                    "status": "passed",
                    "consistent": True,
                    "attempts": attempts,
                    "final_metric_value": working_candidate.primary_metric_value,
                    "final_guard_metrics": working_candidate.guard_metrics,
                    "reasons": ["confirmation passed"],
                }
            ),
        )

    def _should_confirm(
        self,
        *,
        spec: LaneSpec,
        ensemble: object,
        lines_added: int,
        files_touched: list[str],
    ) -> str | None:
        policy = spec.confirmation_policy
        if policy is None or policy.mode == "none":
            return None
        if policy.trigger == "always":
            return "always"
        if policy.trigger == "high_impact_change":
            threshold = max(10, (spec.acceptance.max_lines_added or 20) // 2)
            if len(files_touched) > 1 or lines_added >= threshold:
                return "high_impact_change"
            return None
        metric_gain = _judge_metric(ensemble, "metric", "effective_primary_gain")
        if metric_gain is None:
            return "near_threshold_gain"
        threshold = max(
            policy.min_gain_for_skip_confirmation,
            spec.acceptance.min_primary_gain + policy.near_threshold_band,
        )
        if metric_gain <= threshold:
            return "near_threshold_gain"
        return None

    def _build_intermediate_run(
        self,
        *,
        spec: LaneSpec,
        run_id: str,
        run_started: datetime,
        managed: ManagedWorkspace,
        evaluation: EvaluationResult,
        baseline_eval: EvaluationResult,
        ensemble: object,
        proposal: object | None,
        diff_stats: DiffStats,
        session_id: str | None,
        idea_record: IdeaRecord | None,
        pack: str,
        worker_id: str,
        status: str,
        confirmation_result: ConfirmationResult | None,
        trace_id: str | None = None,
        cognitive_summary: dict[str, object] | None = None,
        run_context: dict[str, Any] | None = None,
    ) -> CandidateRun:
        summary = getattr(proposal, "summary", "autotune candidate")
        metadata = dict(evaluation.metadata)
        metadata["scientific_evidence"] = build_scientific_evidence(
            spec=spec,
            baseline=baseline_eval,
            candidate=evaluation,
        )
        if run_context:
            metadata["run_context"] = dict(run_context)
            metadata.update(run_context)
        return CandidateRun(
            run_id=run_id,
            lane=spec.name,
            started_at=run_started,
            finished_at=datetime.now(timezone.utc),
            status=status,
            parent_commit=managed.workspace.base_ref,
            candidate_commit=managed.workspace.base_ref,
            primary_metric_name=evaluation.primary_metric_name,
            primary_metric_value=evaluation.primary_metric_value,
            guard_metrics=evaluation.guard_metrics,
            idea_summary=summary,
            diff_summary=summarize_diff(
                files_touched=diff_stats.files_touched,
                lines_added=diff_stats.lines_added,
                lines_removed=diff_stats.lines_removed,
            ),
            files_touched=diff_stats.files_touched,
            lines_added=diff_stats.lines_added,
            lines_removed=diff_stats.lines_removed,
            duration_sec=0.0,
            baseline_primary_value=baseline_eval.primary_metric_value,
            raw_primary_gain=_judge_metric(ensemble, "metric", "raw_primary_gain"),
            effective_primary_gain=_judge_metric(ensemble, "metric", "effective_primary_gain"),
            complexity_penalty=_judge_metric(ensemble, "metric", "complexity_penalty"),
            session_id=session_id,
            idea_id=idea_record.idea_id if idea_record else None,
            pack=pack,
            worker_id=worker_id,
            worktree_path=str(managed.workspace.path),
            worktree_branch=managed.workspace.branch,
            judge_summary=ensemble if hasattr(ensemble, "judges") else None,
            confirmation_result=confirmation_result,
            trace_id=trace_id,
            cognitive_summary=dict(cognitive_summary or {}),
            metadata=metadata,
        )

    def _update_idea_memory(self, run: CandidateRun) -> None:
        if not run.idea_id:
            return
        if run.status == "kept":
            self.idea_memory.mark_status(run.idea_id, status="kept", related_run=run.run_id)
        elif run.status == "reverted":
            self.idea_memory.mark_status(run.idea_id, status="rejected", related_run=run.run_id)
        else:
            self.idea_memory.mark_status(run.idea_id, status="tried", related_run=run.run_id)

    def _save_promotion_bundle(
        self,
        *,
        spec: LaneSpec,
        run: CandidateRun,
        session_id: str | None,
        pack: str,
    ) -> None:
        if run.primary_metric_value is None:
            return
        health = self.store.get_lane_health(spec.name)
        gate = evaluate_promotion_gate(run, health)
        run.metadata["promotion_gate"] = gate.to_metadata()
        self.store.save_run(run)
        if not gate.allowed:
            return
        risk_notes = list(run.failure_reason and [run.failure_reason] or [])
        risk_notes.extend(gate.warnings)
        reproduction_commands = [
            f"scripts/sb autotune validate {spec.name}",
            f"scripts/sb autotune run {spec.name} --resume --attempts 1 --pack {pack}",
        ]
        plan = run.metadata.get("target_execution_plan") if isinstance(run.metadata, dict) else None
        if isinstance(plan, dict):
            required_pack = str(plan.get("required_pack") or "").strip()
            if required_pack and required_pack != pack:
                reproduction_commands.append(
                    f"scripts/sb autotune run {spec.name} --resume --attempts 1 --pack {required_pack}"
                )
            for case_id in plan.get("source_replay_case_ids") or []:
                replay_id = str(case_id or "").strip()
                if replay_id:
                    reproduction_commands.append(
                        f"scripts/sb quality run-replay {replay_id} --json"
                    )
            for candidate_id in plan.get("source_candidate_ids") or []:
                source_id = str(candidate_id or "").strip()
                if source_id:
                    reproduction_commands.append(
                        f"scripts/sb autotune benchmark show {source_id} --json"
                    )
        bundle = PromotionBundle(
            promotion_id=f"promo-{run.run_id}",
            lane=spec.name,
            session_id=session_id,
            run_id=run.run_id,
            best_commit=run.candidate_commit,
            parent_commit=run.parent_commit,
            metrics_before={run.primary_metric_name: run.baseline_primary_value},
            metrics_after={run.primary_metric_name: run.primary_metric_value},
            benchmark_results={"pack": pack, "guard_metrics": run.guard_metrics},
            judge_summary=run.judge_summary.model_dump(mode="json") if run.judge_summary else {},
            risk_notes=risk_notes,
            impacted_lanes=[
                candidate.name
                for candidate in self.registry.list()
                if spec.name in candidate.depends_on
            ],
            diff_summary=run.diff_summary,
            reproduction_commands=list(dict.fromkeys(reproduction_commands)),
            checklist=[
                "Review bounded mutable files",
                "Re-run regression pack",
                "Human approves branch promotion",
            ],
            review_priority=_promotion_review_priority(run),
            confirmation_status=run.confirmation_result.status
            if run.confirmation_result
            else "not_required",
        )
        self.store.save_promotion_bundle(bundle)

    def _effective_pack(self, *, spec: LaneSpec, requested_pack: str) -> str:
        if requested_pack != "smoke":
            return requested_pack
        state = self.store.get_lane_state(spec.name)
        benchmark_counts = self.store.benchmark_case_counts(spec.name)
        pressure = self.store.benchmark_pressure(spec.name)
        suggested = pressure.get("suggested_pack_counts", {}) if isinstance(pressure, dict) else {}
        if (
            spec.kind == "prompt"
            and ((state.best_primary_value if state is not None else 0.0) or 0.0) >= 0.99
        ):
            for candidate in ("recent_failures", "hard", "regression"):
                if benchmark_counts.get(candidate, 0) > 0 or suggested.get(candidate, 0) > 0:
                    return candidate
        return requested_pack

    def _supervise_attempt(
        self,
        *,
        spec: LaneSpec,
        requested_pack: str,
        effective_pack: str,
        trace_id: str,
        idea_text: str | None,
    ) -> dict[str, object]:
        benchmark_pressure = self.store.benchmark_pressure(spec.name)
        context_items = self._supervision_context_items(spec.name)
        sources = [item.get("source", "") for item in context_items if item.get("source")]
        salience_payload = {
            "query": f"Optimize lane {spec.name}",
            "content": f"Run autotune for {spec.name} using pack {effective_pack}",
            "requested_pack": requested_pack,
            "effective_pack": effective_pack,
            "idea": idea_text or "",
            "benchmark_pressure": benchmark_pressure,
            "context_items": context_items,
            "sources": sources,
        }
        prana = self._send_layer(
            source=LayerID.PRANA,
            target=LayerID.PRANA,
            kind="energy_check",
            payload=salience_payload,
            trace_id=trace_id,
            priority=0.9,
        )
        summary: dict[str, object] = {
            "requested_pack": requested_pack,
            "effective_pack": effective_pack,
            "benchmark_pressure": benchmark_pressure,
            "context_items": context_items,
            "prana": prana,
            "allowed": prana.get("outcome") != "deferred",
        }
        if prana.get("outcome") == "deferred":
            summary["blocked_stage"] = "prana"
            summary["blocked_reason"] = self._impression_reason(prana)
            return summary

        manas = self._send_layer(
            source=LayerID.INDRIYA,
            target=LayerID.MANAS,
            kind="attended",
            payload=salience_payload,
            trace_id=trace_id,
            priority=0.85,
        )
        summary["manas"] = manas
        if manas.get("outcome") == "deferred":
            summary["allowed"] = False
            summary["blocked_stage"] = "manas"
            summary["blocked_reason"] = self._impression_reason(manas)
            return summary

        buddhi_payload = {
            **salience_payload,
            "context_items": context_items,
            "working_memory": {"context_items": context_items},
            "sources": sources,
        }
        buddhi = self._send_layer(
            source=LayerID.MANAS,
            target=LayerID.BUDDHI,
            kind="reason",
            payload=buddhi_payload,
            trace_id=trace_id,
            priority=0.8,
        )
        summary["buddhi"] = buddhi
        return summary

    def _review_proposal(
        self,
        *,
        spec: LaneSpec,
        proposal: object,
        trace_id: str,
        supervision: dict[str, object],
        mutation_context: dict[str, object],
    ) -> dict[str, object]:
        proposal_files = list(getattr(proposal, "files", []) or [])
        max_files = spec.acceptance.max_files_touched or len(spec.mutable_paths)
        over_broad = len(proposal_files) > max_files or any(
            not is_mutable_path(repo_root=self.repo_root, spec=spec, file_path=path)
            for path in proposal_files
        )
        buddhi = supervision.get("buddhi", {})
        confidence = 0.6
        if isinstance(buddhi, dict):
            confidence = max(0.25, float(buddhi.get("confidence", confidence) or confidence))
        payload = {
            "action_type": "autotune_mutation",
            "decision": getattr(proposal, "summary", "candidate mutation"),
            "output_summary": getattr(proposal, "summary", "candidate mutation"),
            "confidence": confidence,
            "destructive": over_broad,
            "requires_consent": False,
            "consent_given": True,
            "sources": [spec.name, *list(mutation_context.get("recent_failure_types", []))],
            "proposal_files": proposal_files,
            "requested_pack": mutation_context.get("requested_pack"),
            "effective_pack": mutation_context.get("effective_pack"),
        }
        viveka = self._send_layer(
            source=LayerID.BUDDHI,
            target=LayerID.VIVEKA,
            kind="action_proposal",
            payload=payload,
            trace_id=trace_id,
            priority=0.8,
        )
        return {
            "allowed": viveka.get("outcome") != "rejected",
            "blocked_reason": self._impression_reason(viveka),
            "viveka": viveka,
            "over_broad": over_broad,
        }

    def _complete_cognitive_summary(
        self,
        *,
        spec: LaneSpec,
        run_id: str,
        trace_id: str,
        supervision: dict[str, object],
        proposal_review: dict[str, object],
        evaluation: EvaluationResult,
        ensemble: object,
        effective_pack: str,
        requested_pack: str,
        idea_text: str | None,
    ) -> dict[str, object]:
        buddhi = supervision.get("buddhi", {})
        reasoning = buddhi.get("residue", {}) if isinstance(buddhi, dict) else {}
        return {
            **supervision,
            "proposal_review": proposal_review,
            "requested_pack": requested_pack,
            "effective_pack": effective_pack,
            "trace_id": trace_id,
            "run_id": run_id,
            "idea_text": idea_text,
            "reasoning": reasoning,
            "evaluation_summary": {
                "primary_metric_name": evaluation.primary_metric_name,
                "primary_metric_value": evaluation.primary_metric_value,
                "guard_metrics": evaluation.guard_metrics,
            },
            "ensemble": ensemble.model_dump(mode="json") if hasattr(ensemble, "model_dump") else {},
            "recent_failure_types": mutation_context_failure_types(
                supervision.get("benchmark_pressure", {}) if isinstance(supervision, dict) else {}
            ),
        }

    def _record_cognitive_outcome(self, *, run: CandidateRun, spec: LaneSpec) -> None:
        trace_id = run.trace_id or _trace_id(run.run_id)
        run.cognitive_summary.setdefault("trace_id", trace_id)
        karma = self._send_layer(
            source=LayerID.BUDDHI,
            target=LayerID.KARMA,
            kind="execute",
            payload={
                "action_type": "autotune_run",
                "query": f"{spec.name}:{run.run_id}",
                "output_summary": run.idea_summary,
                "outcome": run.status,
                "confidence": float(run.primary_metric_value or 0.5),
                "lesson": run.failure_reason or f"run {run.status}",
            },
            trace_id=trace_id,
            priority=0.7,
        )
        if karma:
            run.cognitive_summary["karma"] = karma
        chitta = self._send_layer(
            source=LayerID.KARMA,
            target=LayerID.CHITTA,
            kind="consolidate",
            payload={
                "content": f"{spec.name} {run.status}: {run.idea_summary}",
                "output_summary": run.idea_summary,
                "trace_id": trace_id,
                "status": run.status,
                "lane": spec.name,
            },
            trace_id=trace_id,
            priority=0.6,
        )
        if chitta:
            run.cognitive_summary["chitta"] = chitta
        reflection = self._send_layer(
            source=LayerID.ATMAN,
            target=LayerID.ATMAN,
            kind="reflect",
            payload={
                "trace_id": trace_id,
                "lane": spec.name,
                "run_id": run.run_id,
                "status": run.status,
                "confidence": float(run.primary_metric_value or 0.0),
            },
            trace_id=trace_id,
            priority=0.6,
        )
        if reflection:
            run.cognitive_summary["atman_reflection"] = reflection.get("residue", {})

    def _blocked_run(
        self,
        *,
        spec: LaneSpec,
        run_id: str,
        trace_id: str,
        run_started: datetime,
        attempt_started: float,
        base_ref: str,
        idea_text: str | None,
        session_id: str | None,
        idea_record: IdeaRecord | None,
        worker_id: str,
        pack: str,
        blocked_stage: str,
        blocked_reason: str,
        cognitive_summary: dict[str, object],
        worktree_path: str | None = None,
        worktree_branch: str | None = None,
        run_context: dict[str, Any] | None = None,
    ) -> CandidateRun:
        metadata = {"trace_id": trace_id, "requested_pack": pack, "effective_pack": pack}
        if run_context:
            metadata["run_context"] = dict(run_context)
            metadata.update(run_context)
        run = CandidateRun(
            run_id=run_id,
            lane=spec.name,
            started_at=run_started,
            finished_at=datetime.now(timezone.utc),
            status="failed",
            parent_commit=base_ref,
            candidate_commit=f"blocked:{base_ref}",
            primary_metric_name=spec.metric.primary,
            primary_metric_value=None,
            guard_metrics={},
            idea_summary=idea_text or "autotune candidate",
            diff_summary=[],
            files_touched=[],
            lines_added=0,
            lines_removed=0,
            duration_sec=round(time.perf_counter() - attempt_started, 3),
            failure_reason=blocked_reason,
            failure_class=f"{blocked_stage}_blocked",
            session_id=session_id,
            idea_id=idea_record.idea_id if idea_record else None,
            pack=pack,
            worker_id=worker_id,
            worktree_path=worktree_path,
            worktree_branch=worktree_branch,
            trace_id=trace_id,
            blocked_stage=blocked_stage,
            blocked_reason=blocked_reason,
            cognitive_summary=dict(cognitive_summary),
            metadata=metadata,
        )
        self._write_experience(
            run=run,
            spec=spec,
            workspace_root=Path(worktree_path) if worktree_path else None,
        )
        self._record_cognitive_outcome(run=run, spec=spec)
        return run

    def _supervision_context_items(self, lane: str) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        for run in self.store.list_runs(lane=lane, limit=5):
            items.append(
                {
                    "source": f"run:{run.run_id}",
                    "content": run.idea_summary,
                    "status": run.status,
                    "score": run.primary_metric_value or 0.0,
                    "failure_reason": run.failure_reason,
                }
            )
        for candidate in self.store.list_benchmark_candidates(lane=lane, limit=5):
            items.append(
                {
                    "source": f"benchmark:{candidate.candidate_id}",
                    "content": candidate.query,
                    "failure_type": candidate.failure_type,
                    "status": candidate.status,
                    "severity": candidate.severity,
                }
            )
        return items

    def _send_layer(
        self,
        *,
        source: LayerID,
        target: LayerID,
        kind: str,
        payload: dict[str, object],
        trace_id: str,
        priority: float,
    ) -> dict[str, object]:
        handler = self.antahkarana.get_handler(target)
        if handler is None:
            return {}
        impression = self.antahkarana.send(
            Impulse(
                source=source,
                target=target,
                kind=kind,
                payload=payload,
                trace_id=trace_id,
                priority=priority,
            ),
            ctx=self.kernel_ctx,
        )
        return {
            "layer": impression.layer.value,
            "outcome": impression.outcome,
            "confidence": impression.confidence,
            "residue": impression.residue,
        }

    def _impression_reason(self, impression: dict[str, object]) -> str:
        residue = impression.get("residue", {}) if isinstance(impression, dict) else {}
        if isinstance(residue, dict):
            value = residue.get("reason") or residue.get("concerns") or residue.get("error")
            if isinstance(value, list):
                return "; ".join(str(item) for item in value)
            if value:
                return str(value)
        return "blocked"

    def _mutation_context(
        self,
        *,
        spec: LaneSpec,
        pack: str,
        effective_pack: str,
        baseline_eval: EvaluationResult,
        idea_text: str | None,
        trace_id: str,
        idea_record: IdeaRecord | None = None,
    ) -> dict[str, object]:
        recent_candidates = self.store.list_benchmark_candidates(
            lane=spec.name,
            statuses=["pending_triage", "needs_enrichment", "triaged", "promoted", "proposed"],
            limit=12,
        )
        benchmark_counts = self.store.benchmark_case_counts(spec.name)
        pressure = self.store.benchmark_pressure(spec.name)
        smoke_saturated = bool(
            spec.kind == "prompt"
            and effective_pack in {"smoke", "recent_failures"}
            and (baseline_eval.primary_metric_value or 0.0) >= 0.99
            and any(benchmark_counts.get(name, 0) > 0 for name in ("hard", "recent_failures"))
        )
        llm_provider = self._resolve_llm_provider()
        # Expose the consuming idea's ``target_files`` so per-lane
        # mutators that need a specific file (e.g. kernel_agent_prompt,
        # which edits a specific kernel YAML) can find it. Mutators
        # that don't care simply ignore the key.
        idea_target_files: list[str] = []
        if idea_record is not None and idea_record.target_files:
            idea_target_files = list(idea_record.target_files)
        return {
            "requested_pack": pack,
            "effective_pack": effective_pack,
            "smoke_saturated": smoke_saturated,
            "benchmark_counts": benchmark_counts,
            "recent_candidates": recent_candidates,
            "benchmark_pressure": pressure,
            "recent_failure_types": mutation_context_failure_types(pressure),
            "recent_run_context": self._supervision_context_items(spec.name),
            "experience_history": self._experience_context(spec),
            "trace_id": trace_id,
            "idea_text": idea_text,
            "idea_record": idea_record,
            "target_files": idea_target_files,
            "llm_provider": llm_provider,
            "ctx": self.kernel_ctx,
        }

    def _experience_context(self, spec: LaneSpec) -> dict[str, object]:
        try:
            return HarnessExperienceStore(self.store.artifacts_root).build_proposer_context(
                lane=spec.name,
                primary_direction=spec.metric.direction,
                limit=8,
            )
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"error": str(exc)}

    def _write_experience(
        self,
        *,
        run: CandidateRun,
        spec: LaneSpec,
        workspace_root: Path | None = None,
        baseline_eval: EvaluationResult | None = None,
        candidate_eval: EvaluationResult | None = None,
        proposal: MutationProposal | None = None,
        mutation_context: dict[str, object] | None = None,
    ) -> None:
        try:
            record = HarnessExperienceStore(self.store.artifacts_root).write_candidate(
                run=run,
                primary_direction=spec.metric.direction,
                workspace_root=workspace_root,
                baseline_eval=baseline_eval,
                candidate_eval=candidate_eval,
                proposal=proposal,
                mutation_context=mutation_context,
            )
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            run.metadata["experience_error"] = str(exc)
            return
        run.metadata["experience_dir"] = record.artifact_dir
        run.metadata["experience_manifest"] = record.manifest_file
        run.cognitive_summary["experience"] = {
            "artifact_dir": record.artifact_dir,
            "manifest_file": record.manifest_file,
            "score_file": record.score_file,
            "trace_files": record.trace_files,
        }


_LANE_NAME_STRATEGIES: dict[str, type] = {
    "antahkarana_loop": AntahkaranaTuningMutationStrategy,
    "autodata": AutoDataTuningMutationStrategy,
    "superpower_worker": SuperpowerWorkerPolicyMutationStrategy,
    "kernel_agent_prompt": KernelAgentPromptMutationStrategy,
}


def _mutation_strategy(spec):
    """Pick a mutation strategy.

    Prefers a lane-name match — that's the precise dispatch and survives
    spec.kind reuse across lanes. Falls back to ``spec.kind`` so existing
    retrieval/prompt/router lanes work unchanged.
    """

    cls = _LANE_NAME_STRATEGIES.get(spec.name)
    if cls is not None:
        return cls()
    if spec.kind == "retrieval":
        return ConfigMutationStrategy()
    if spec.kind == "planner":
        return AntahkaranaTuningMutationStrategy()
    if spec.kind == "worker":
        return SuperpowerWorkerPolicyMutationStrategy()
    return PromptMutationStrategy()


def _run_id(lane: str, attempt_index: int) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    return f"{lane}-{stamp}-a{attempt_index + 1}"


def _trace_id(run_id: str) -> str:
    return f"autotune-{run_id}"


def _token_usage(metadata: dict[str, object]) -> int | None:
    value = metadata.get("token_usage")
    return int(value) if isinstance(value, (int, float)) else None


def _judge_metric(ensemble: object, judge: str, key: str) -> float | None:
    if not hasattr(ensemble, "judges"):
        return None
    for item in ensemble.judges:
        if item.judge == judge:
            raw = item.details.get(key)
            return float(raw) if isinstance(raw, (int, float)) else None
    return None


def _classify_failure(exc: Exception) -> str:
    text = str(exc).lower()
    if "timeout" in text:
        return "timeout"
    if "syntax" in text or "parse" in text:
        return "syntax_error"
    if "git" in text or "worktree" in text:
        return "git_error"
    if "mutation" in text:
        return "mutation_error"
    if "evaluate" in text or "fixture" in text:
        return "evaluator_error"
    return "scheduler_error"


def _target_confirmation_pack(run_context: dict[str, Any] | None) -> str | None:
    if not isinstance(run_context, dict):
        return None
    plan = run_context.get("target_execution_plan")
    if not isinstance(plan, dict):
        return None
    pack = str(plan.get("confirmation_pack") or "").strip()
    return pack or None


def _confirmation_mode(mode: str) -> str:
    mapping = {
        "rerun_once": "rerun",
        "extended_pack": "expanded_pack",
        "pairwise_repeat": "pairwise",
    }
    return mapping.get(mode, mode)


def _confirmation_pack(*, mode: str, initial_pack: object, fallback_pack: str | None) -> str:
    if mode == "rerun" and isinstance(initial_pack, str) and initial_pack:
        return initial_pack
    if isinstance(fallback_pack, str) and fallback_pack:
        return fallback_pack
    return "regression"


def _change_summary(*, proposal: object, diff_stats: DiffStats) -> ChangeSummary:
    metadata = getattr(proposal, "metadata", {}) if hasattr(proposal, "metadata") else {}
    config_changes: dict[str, tuple[object, object]] = {}
    profile = metadata.get("retrieval_profile")
    if isinstance(profile, dict):
        config_changes = {key: (None, value) for key, value in profile.items()}
    prompt_payload = metadata.get("prompt_payload")
    prompt_sections_changed = []
    if isinstance(prompt_payload, dict) and "text" in prompt_payload:
        prompt_sections_changed.append(str(metadata.get("prompt_section", "text")))
    semantic_summary = [getattr(proposal, "summary", "candidate mutation")]
    attribution_hints = [
        f"changed_files={len(diff_stats.files_touched)}",
        f"lines_added={diff_stats.lines_added}",
    ]
    target_failure_types = metadata.get("target_failure_types")
    if isinstance(target_failure_types, list) and target_failure_types:
        attribution_hints.append(
            f"target_failure_types={','.join(str(item) for item in target_failure_types)}"
        )
    search_mode = metadata.get("search_mode")
    if isinstance(search_mode, str) and search_mode:
        attribution_hints.append(f"search_mode={search_mode}")
    return ChangeSummary(
        files=diff_stats.files_touched,
        config_changes=config_changes,
        prompt_sections_changed=prompt_sections_changed,
        semantic_summary=semantic_summary,
        attribution_hints=attribution_hints,
    )


def mutation_context_failure_types(pressure: dict[str, object]) -> list[str]:
    counts = pressure.get("failure_type_counts", {}) if isinstance(pressure, dict) else {}
    if not isinstance(counts, dict):
        return []
    return [
        str(item[0])
        for item in sorted(
            counts.items(),
            key=lambda item: (-int(item[1]) if isinstance(item[1], int) else 0, str(item[0])),
        )
        if item[1]
    ]


def _best_run(*, spec: LaneSpec, runs: list[CandidateRun]) -> CandidateRun | None:
    if not runs:
        return None
    if spec.metric.direction == "min":
        return min(runs, key=lambda item: _metric_value(item, none_value=float("inf")))
    return max(runs, key=lambda item: _metric_value(item, none_value=float("-inf")))


def _metric_value(run: CandidateRun, *, none_value: float) -> float:
    if run.primary_metric_value is None:
        return none_value
    return float(run.primary_metric_value)


def _promotion_review_priority(run: CandidateRun) -> float:
    gain = float(run.effective_primary_gain or run.raw_primary_gain or 0.0)
    confirmation_bonus = (
        1.0 if run.confirmation_result and run.confirmation_result.status == "passed" else 0.25
    )
    pack_bonus = 1.0 if run.pack in {"hard", "recent_failures"} else 0.0
    risk_penalty = min(1.5, 0.25 * len(run.diff_summary))
    return round(max(0.0, (gain * 100.0) + confirmation_bonus + pack_bonus - risk_penalty), 4)
