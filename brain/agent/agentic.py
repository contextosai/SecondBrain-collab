"""AgenticRuntime — Planner → Execute → Critique loop.

Lives in ``brain/agent/`` alongside the existing AgentHarness.
The harness handles interactive REPL turns; AgenticRuntime handles
goal-directed, multi-step agentic tasks.

Execution uses wave-based parallel lanes: ``_compute_waves()`` groups
steps by dependency level and ``_execute_plan()`` runs each wave
concurrently via ``ThreadPoolExecutor`` (up to ``max_workers=4``).
Steps with no shared dependencies run in the same wave; sequential
chains produce one wave per step.  ``AgenticRunRecord.parallel_steps``
records the total number of steps dispatched concurrently.

Usage::

    from brain.agent.agentic import AgenticRuntime
    from brain.kernel.run_context import RunContext

    runtime = AgenticRuntime()
    ctx = RunContext.create(agent_name="agentic", intent=goal)
    record = runtime.run(goal, ctx)
    print(record.parallel_steps)   # steps that ran concurrently

Dry-run::

    ctx.metadata["dry_run"] = True
    record = runtime.run(goal, ctx)   # no ToolExecutor calls made
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from brain.agent.context_channels import (
    advance_agentic_context_channels,
    build_initial_agentic_context_channels,
)
from brain.config import get_settings
from brain.eval.prompt_runtime import generate_with_prompt
from brain.institutional import InstitutionalMemoryStore
from brain.institutional.models import DecisionRight
from brain.institutional.protocols import load_role_protocols
from brain.institutional.runtime import build_agentic_artifacts, merge_institutional_metadata
from brain.kernel.run_context import RunContext
from brain.memory.review_queue import MemoryReviewQueueStore
from brain.obs.trace_store import DecisionTraceStore
from brain.obs.tracing import span
from brain.prompts import PromptStore
from brain.tasks.model import (
    AgenticRunRecord,
    Critique,
    Plan,
    PlanStep,
    StepArtifact,
)

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)

_DRY_RUN_KEY = "dry_run"

# Approximate cost model (USD cents per token) for budget enforcement.
# Haiku-class (FAST): $0.00025/1K in, $0.00125/1K out → cents
# Sonnet-class (DEEP): $0.003/1K in, $0.015/1K out → cents
_COST_FAST_IN_CENTS_PER_TOKEN: float = 0.000025
_COST_FAST_OUT_CENTS_PER_TOKEN: float = 0.000125
_COST_DEEP_IN_CENTS_PER_TOKEN: float = 0.0003
_COST_DEEP_OUT_CENTS_PER_TOKEN: float = 0.0015


@lru_cache(maxsize=4)
def _protocol_registry_for_path(path: str):
    return load_role_protocols(path)


def _estimate_cost_cents(input_tokens: int, output_tokens: int, tier: str = "fast") -> float:
    """Estimate cost in USD cents for a provider call."""
    if tier == "deep":
        return (
            input_tokens * _COST_DEEP_IN_CENTS_PER_TOKEN
            + output_tokens * _COST_DEEP_OUT_CENTS_PER_TOKEN
        )
    return (
        input_tokens * _COST_FAST_IN_CENTS_PER_TOKEN
        + output_tokens * _COST_FAST_OUT_CENTS_PER_TOKEN
    )


def _artifact_blocked_reason(error: str) -> str | None:
    normalized = (error or "").strip().lower()
    if "delegation budget exhausted for recursive child runs" in normalized:
        return "delegation_budget"
    if "wall-clock budget exhausted for recursive child runs" in normalized:
        return "wall_clock_budget"
    if "recursive delegation depth exhausted for child runs" in normalized:
        return "recursive_depth"
    if "institutional protocol denied execution:" in normalized:
        return "protocol_execution"
    return None


def _artifact_trace_status(artifact: StepArtifact) -> str:
    if artifact.ok:
        return "completed"
    if _artifact_blocked_reason(str(artifact.error or "")) is not None:
        return "blocked"
    return "failed"


def _trace_status_for_record(record: AgenticRunRecord) -> str:
    statuses = [_artifact_trace_status(artifact) for artifact in record.artifacts]
    if "blocked" in statuses:
        return "blocked"
    if "failed" in statuses or not record.critique.passed:
        return "failed"
    return "completed"


def _governance_denial_decisions(record: AgenticRunRecord) -> list[dict[str, Any]]:
    steps_by_id = {step.step_id: step for step in record.plan.steps}
    decisions: list[dict[str, Any]] = []
    for artifact in record.artifacts:
        blocked_reason = _artifact_blocked_reason(str(artifact.error or ""))
        if blocked_reason is None:
            continue
        step = steps_by_id.get(artifact.step_id)
        tool_id = getattr(step, "tool_id", None) if step is not None else None
        approval_gate = getattr(step, "approval_gate", None) if step is not None else None
        constraint_prefix = (
            "budget_guard" if blocked_reason != "protocol_execution" else "protocol_guard"
        )
        decisions.append(
            {
                "decision_id": f"{record.plan.plan_id}.{artifact.step_id}.{constraint_prefix}",
                "result": "deny",
                "reason": str(artifact.error or "governance guard"),
                "tool_id": tool_id,
                "approval_gate": approval_gate,
                "constraint": blocked_reason,
            }
        )
    return decisions


def _trace_error_payload(record: AgenticRunRecord) -> dict[str, Any] | None:
    payload: dict[str, Any] = {}
    blocked_steps = [
        {
            "step_id": artifact.step_id,
            "error": str(artifact.error or ""),
            "reason": _artifact_blocked_reason(str(artifact.error or "")),
        }
        for artifact in record.artifacts
        if _artifact_trace_status(artifact) == "blocked"
    ]
    if blocked_steps:
        payload["blocked_steps"] = blocked_steps
    if not record.critique.passed:
        payload["failures"] = list(record.critique.failures)
    return payload or None


def _recursive_budget_block_count(record: AgenticRunRecord) -> int:
    return sum(
        1
        for artifact in record.artifacts
        if _artifact_blocked_reason(str(artifact.error or "")) is not None
    )


def _commit_gate_summary(goal: str) -> str:
    first_line = " ".join(goal.strip().splitlines())
    summary = first_line[:72].strip()
    return summary or "agentic session"


# ---------------------------------------------------------------------------
# AgenticRuntime
# ---------------------------------------------------------------------------


class AgenticRuntime:
    """Planner → Execute → Critique orchestration loop.

    Delegates planning to ``LLMPlanner``, execution to ``ToolExecutor`` (per-step),
    and critique to ``AgenticCritic`` — all via lazy imports to keep this module
    import-clean.
    """

    def __init__(
        self,
        tool_registry: Any | None = None,
        prompt_registry: Any | None = None,
        critic_tier: str = "fast",
        provider: str | None = None,
        event_log: Any | None = None,
        callbacks: Any | None = None,
        commit_gate: Any | None = None,
        commit_gate_root: str | Path | None = None,
    ) -> None:
        self._tool_registry = tool_registry
        self._prompt_registry = prompt_registry
        self._critic_tier = critic_tier  # "fast" | "deep"
        self._provider_override = provider  # e.g. "anthropic", "openai", "local"
        self._event_log = event_log
        self._callbacks = callbacks  # AgentCallbacks | None — for step-level streaming
        self._commit_gate = commit_gate
        self._commit_gate_root = (
            Path(commit_gate_root).resolve() if commit_gate_root is not None else None
        )
        self._last_record: AgenticRunRecord | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(
        self,
        goal: str,
        ctx: RunContext,
        available_tool_ids: list[str] | None = None,
        max_iterations: int | None = None,
    ) -> AgenticRunRecord:
        """Execute the full Planner→Execute→Critique loop for *goal*."""
        from brain.providers.router import ModelRouter
        from brain.tasks.llm_planner import LLMPlanner

        dry_run = bool(ctx.metadata.get(_DRY_RUN_KEY, False))
        router = ModelRouter(override_provider=self._provider_override)
        planner = LLMPlanner(
            router=router,
            prompt_registry=self._prompt_registry,
            event_log=self._event_log,
        )
        critic = _AgenticCritic(
            router=router,
            critic_tier=self._critic_tier,
            event_log=self._event_log,
        )

        wall_start = time.perf_counter()

        with span("agentic.run", trace_id=ctx.trace_id) as sp:
            _safe_attr(sp, "goal", goal[:200])
            _safe_attr(sp, "run_id", ctx.run_id)
            _safe_attr(sp, "dry_run", str(dry_run))

            # ── Plan ──────────────────────────────────────────────────────
            with span("agentic.plan", trace_id=ctx.trace_id):
                plan = planner.plan(goal, ctx, available_tool_ids, max_iterations=max_iterations)
            # Charge planning tokens against cost budget (DEEP tier)
            if not dry_run:
                ctx.budget.add_cost(
                    _estimate_cost_cents(planner.input_tokens, planner.output_tokens, tier="deep")
                )
            context_channels = build_initial_agentic_context_channels(goal, plan)

            max_iters = plan.max_iterations
            best_critique: Critique | None = None
            artifacts: list[StepArtifact] = []
            iteration = 1
            parallel_steps = 0

            for iteration in range(1, max_iters + 1):
                _safe_attr(sp, "iteration", str(iteration))

                # Stop if cost budget is exhausted before starting next wave
                if not dry_run and ctx.budget.cost_budget_exceeded():
                    logger.warning(
                        "AgenticRuntime: cost budget exceeded before iteration %d", iteration
                    )
                    break

                # ── Execute ───────────────────────────────────────────────
                extra = (
                    best_critique.repair_steps
                    if (best_critique and best_critique.repair_steps)
                    else None
                )
                with span(f"agentic.execute.{iteration}", trace_id=ctx.trace_id):
                    artifacts, p_count = _execute_plan(
                        plan,
                        ctx,
                        self._tool_registry,
                        dry_run,
                        extra,
                        callbacks=self._callbacks,
                    )
                parallel_steps += p_count

                if dry_run:
                    best_critique = Critique(plan_id=plan.plan_id, passed=True)
                    context_channels = advance_agentic_context_channels(
                        context_channels,
                        goal=goal,
                        plan=plan,
                        artifacts=artifacts,
                        critique=best_critique,
                        iteration=iteration,
                    )
                    break

                # ── Critique ──────────────────────────────────────────────
                with span(f"agentic.critique.{iteration}", trace_id=ctx.trace_id):
                    prev_in = critic.input_tokens
                    prev_out = critic.output_tokens
                    critique = critic.critique(plan, artifacts, ctx, iteration=iteration, goal=goal)
                    critic_in_this_iter = critic.input_tokens - prev_in
                    critic_out_this_iter = critic.output_tokens - prev_out
                    ctx.budget.add_cost(
                        _estimate_cost_cents(
                            critic_in_this_iter,
                            critic_out_this_iter,
                            tier=self._critic_tier,
                        )
                    )
                best_critique = critique
                context_channels = advance_agentic_context_channels(
                    context_channels,
                    goal=goal,
                    plan=plan,
                    artifacts=artifacts,
                    critique=critique,
                    iteration=iteration,
                )

                if critique.passed:
                    break

            wall_ms = int((time.perf_counter() - wall_start) * 1000)
            final_answer = _synthesize(goal, artifacts)
            episode_summary = (
                f"agentic run: goal={goal[:80]!r} steps={len(plan.steps)} "
                f"ok={sum(1 for a in artifacts if a.ok)} passed={best_critique.passed if best_critique else False}"  # noqa: E501
            )

            total_tokens = planner.total_tokens + critic.total_tokens
            record = AgenticRunRecord(
                run_id=ctx.run_id,
                goal=goal,
                plan=plan,
                artifacts=artifacts,
                critique=best_critique or Critique(plan_id=plan.plan_id, passed=False),
                mode=plan.mode,
                context_channels=context_channels,
                final_answer=final_answer,
                episode_summary=episode_summary,
                total_tokens=total_tokens,
                wall_ms=wall_ms,
                dry_run=dry_run,
                iterations=iteration,
                parallel_steps=parallel_steps,
            )
            institutional = build_agentic_artifacts(record, ctx)
            record.challenge_refs = [f"{record.run_id}:challenge"]
            record.verification_refs = [f"{record.run_id}:verification"]
            record.uncertainty = list(institutional.run_graph.uncertainty)
            record.contradictions = list(institutional.run_graph.contradictions)
            record.reconciliation_status = institutional.run_graph.reconciliation_status
            record.institutional_artifacts = institutional.model_dump(mode="json")
            commit_gate_result = self._finalize_commit_gate(record)
            if commit_gate_result is not None:
                record.institutional_artifacts["commit_gate"] = commit_gate_result

            _safe_attr(sp, "wall_ms", str(wall_ms))
            _safe_attr(sp, "passed", str(record.critique.passed))

        _store_episode(record, ctx)
        self._persist_trace(record, ctx)
        self._last_record = record
        return record

    @property
    def last_record(self) -> AgenticRunRecord | None:
        return self._last_record

    def _finalize_commit_gate(self, record: AgenticRunRecord) -> dict[str, Any] | None:
        if self._commit_gate is None or record.dry_run:
            return None
        root = self._commit_gate_root
        if root is None:
            root = Path(get_settings().shell_exec.cwd_root).resolve()
        try:
            result = self._commit_gate.finalize(root, summary=_commit_gate_summary(record.goal))
        except Exception as exc:
            logger.warning("AgenticRuntime: commit gate failed", exc_info=True)
            return {
                "ok": False,
                "error": str(exc),
                "root": str(root),
            }
        return {
            "ok": bool(getattr(result, "ok", False)),
            "smoke_ran": bool(getattr(result, "smoke_ran", False)),
            "smoke_passed": bool(getattr(result, "smoke_passed", False)),
            "committed": bool(getattr(result, "committed", False)),
            "stashed": bool(getattr(result, "stashed", False)),
            "progress_appended": bool(getattr(result, "progress_appended", False)),
            "commit_sha": str(getattr(result, "commit_sha", "") or ""),
            "stash_ref": str(getattr(result, "stash_ref", "") or ""),
            "files_touched": list(getattr(result, "files_touched", []) or []),
            "error": str(getattr(result, "error", "") or ""),
            "root": str(root),
        }

    def _persist_trace(self, record: AgenticRunRecord, ctx: RunContext) -> None:
        if self._event_log is None:
            return
        db_path = getattr(self._event_log, "db_path", None)
        if db_path is None:
            return
        institutional = build_agentic_artifacts(record, ctx)
        store = DecisionTraceStore(db_path)
        try:
            institutional_store = InstitutionalMemoryStore(db_path)
            institutional.policy_decisions = institutional_store.enrich_policy_decisions(
                institutional.policy_decisions,
                protocol_id=institutional.protocol_id,
            )
            trace_status = _trace_status_for_record(record)
            recursive_budget_block_count = _recursive_budget_block_count(record)
            decision_log = institutional_store.enrich_decision_log(
                [
                    {
                        "decision_id": f"{record.plan.plan_id}.critique",
                        "result": "allow" if record.critique.passed else "deny",
                        "reason": "; ".join(
                            record.critique.failures or record.critique.constitutional_issues
                        )
                        or "agentic critique",
                    },
                    *_governance_denial_decisions(record),
                ],
                protocol_id="constitutional_society_v1",
            )
            trace_id = store.record(
                trace_id=ctx.trace_id,
                request_id=record.run_id,
                task_graph_id=record.plan.plan_id,
                goal=record.goal,
                status=trace_status,
                started_at=ctx.created_at_iso,
                ended_at=datetime.now(timezone.utc).isoformat(),
                latency_ms=record.wall_ms,
                session_id=ctx.session_id or None,
                correlation_id=record.run_id,
                decision_log=decision_log,
                tool_calls=[
                    {
                        "tool_id": artifact.step_id,
                        "status": "success" if artifact.ok else _artifact_trace_status(artifact),
                        "trace_id": ctx.trace_id,
                    }
                    for artifact in record.artifacts
                ],
                step_results=[
                    {
                        "step_id": artifact.step_id,
                        "status": _artifact_trace_status(artifact),
                        "output": artifact.tool_result or artifact.text_output,
                        "error": artifact.error,
                    }
                    for artifact in record.artifacts
                ],
                error=_trace_error_payload(record),
                metadata=merge_institutional_metadata(
                    {
                        "agent_name": ctx.agent_name,
                        "run_id": record.run_id,
                        "parallel_steps": record.parallel_steps,
                        "context_channels": {
                            "journal_entries": len(record.context_channels.journal),
                            "review_findings": len(record.context_channels.review),
                            "timeline_events": len(record.context_channels.timeline),
                            "timeline_confidence": record.context_channels.timeline_confidence,
                            "gaps": list(record.context_channels.gaps),
                        },
                    },
                    institutional,
                ),
            )
            self._event_log.log_event(
                event_type="trace.persisted",
                actor="agent",
                session_id=ctx.session_id or None,
                inputs={"run_id": record.run_id},
                outputs={
                    "trace_id": trace_id,
                    "status": trace_status,
                    "recursive_budget_block_count": recursive_budget_block_count,
                    "has_recursive_budget_block": recursive_budget_block_count > 0,
                },
                status="completed",
                trace_id=trace_id,
                metadata={"source": "AgenticRuntime._persist_trace"},
            )
            institutional_store.persist_trace_precedents(
                institutional,
                source_trace_id=trace_id,
                source_run_id=record.run_id,
            )
            if institutional.memory_write_proposal.items:
                MemoryReviewQueueStore(db_path, event_log=self._event_log).enqueue(
                    institutional.memory_write_proposal,
                    source_trace_id=trace_id,
                    source_run_id=record.run_id,
                    protocol_id=institutional.protocol_id,
                    surface=institutional.surface,
                    metadata={"agent_name": ctx.agent_name},
                )
        except Exception:
            logger.debug("AgenticRuntime: trace persistence failed", exc_info=True)


# ---------------------------------------------------------------------------
# AgenticCritic (private — only used by AgenticRuntime)
# ---------------------------------------------------------------------------


class _AgenticCritic:
    def __init__(
        self,
        router: Any,
        critic_tier: str = "fast",
        event_log: Any | None = None,
    ) -> None:
        self._router = router
        self._critic_tier = critic_tier  # "fast" | "deep"
        self._event_log = event_log
        self.total_tokens: int = 0  # accumulated across all LLM calls
        self.input_tokens: int = 0  # input (prompt) tokens — for accurate cost
        self.output_tokens: int = 0  # output (completion) tokens

    def critique(
        self,
        plan: Plan,
        artifacts: list[StepArtifact],
        ctx: RunContext,
        iteration: int = 1,
        goal: str = "",
    ) -> Critique:
        artifact_map = {a.step_id: a for a in artifacts}
        failures: list[str] = []
        critique_input_tokens = 0

        for step in plan.steps:
            if not step.success_criteria:
                continue
            artifact = artifact_map.get(step.step_id)
            if artifact is None:
                failures.append(f"{step.step_id}: artifact missing")
                continue
            if not artifact.ok:
                failures.append(f"{step.step_id}: execution failed — {artifact.error}")
                continue
            passed, in_t, _out_t = self._eval_criterion(step, artifact, ctx)
            critique_input_tokens += in_t
            if not passed:
                failures.append(f"{step.step_id}: '{step.success_criteria}' not met")

        repair: list[PlanStep] = []
        if failures and iteration < 2:
            repair, in_t, _out_t = self._repair_steps(plan, failures, ctx)
            critique_input_tokens += in_t

        # Constitutional check on aggregated final answer
        final_answer = "\n".join(a.text_output for a in artifacts if a.ok)
        const_issues, in_t, _out_t = self._constitutional_check(
            goal=goal or plan.goal,
            final_answer=final_answer,
            ctx=ctx,
        )
        critique_input_tokens += in_t

        ctx.budget.add_prompt_tokens(critique_input_tokens)

        return Critique(
            plan_id=plan.plan_id,
            passed=(not failures) and (not const_issues),
            failures=failures,
            repair_steps=repair,
            constitutional_issues=const_issues,
        )

    def _constitutional_check(
        self,
        goal: str,
        final_answer: str,
        ctx: RunContext | None = None,
    ) -> tuple[list[str], int, int]:
        """Return (issues, input_tokens, output_tokens)."""
        provider = self._provider()
        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="agentic.critic.constitutional",
                variables={"goal": goal, "final_answer": final_answer[:2000]},
                tools=[],
                tool_choice="none",
                request_text=goal,
                context_text=final_answer[:2000],
                callsite="agentic.critic.constitutional",
                session_id=ctx.session_id if ctx is not None else None,
                trace_id=ctx.trace_id if ctx is not None else None,
                event_log=self._event_log,
            )
            result = runtime.result
            in_t, out_t = result.input_tokens, result.output_tokens
            self.input_tokens += in_t
            self.output_tokens += out_t
            self.total_tokens += in_t + out_t
            data = _parse_json((result.text or "").strip())
            if isinstance(data, dict) and not data.get("passed", True):
                return data.get("issues", ["Constitutional check failed"]), in_t, out_t
            return [], in_t, out_t
        except Exception as exc:  # noqa: BLE001
            logger.debug("Constitutional check error: %s", exc)
        return [], 0, 0

    def _provider(self) -> Any:
        """Return the critique provider for the configured tier."""
        if self._critic_tier == "deep":
            return self._router.for_critique_deep()
        return self._router.for_critique()

    def _eval_criterion(
        self,
        step: PlanStep,
        artifact: StepArtifact,
        ctx: RunContext | None = None,
    ) -> tuple[bool, int, int]:
        """Return (passed, input_tokens, output_tokens)."""
        provider = self._provider()
        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="agentic.critic.criterion",
                variables={
                    "step_description": step.description,
                    "success_criteria": step.success_criteria,
                    "artifact_text": artifact.text_output[:500],
                },
                tools=[],
                tool_choice="none",
                request_text=step.description,
                context_text=artifact.text_output[:500],
                callsite="agentic.critic.criterion",
                session_id=ctx.session_id if ctx is not None else None,
                trace_id=ctx.trace_id if ctx is not None else None,
                event_log=self._event_log,
            )
            result = runtime.result
            in_t, out_t = result.input_tokens, result.output_tokens
            self.input_tokens += in_t
            self.output_tokens += out_t
            self.total_tokens += in_t + out_t
            data = _parse_json((result.text or "").strip())
            passed = bool(data.get("passed", True)) if isinstance(data, dict) else True
            return passed, in_t, out_t
        except Exception as exc:  # noqa: BLE001
            logger.warning("AgenticCritic: criterion eval failed: %s — assuming pass", exc)
            return True, 0, 0

    def _repair_steps(
        self,
        plan: Plan,
        failures: list[str],
        ctx: RunContext | None = None,
    ) -> tuple[list[PlanStep], int, int]:
        provider = self._provider()
        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="agentic.critic.repair",
                variables={
                    "goal": plan.goal,
                    "failures_bullets": "\n".join(f"- {failure}" for failure in failures),
                },
                tools=[],
                tool_choice="none",
                request_text=plan.goal,
                context_text="\n".join(failures),
                callsite="agentic.critic.repair",
                session_id=ctx.session_id if ctx is not None else None,
                trace_id=ctx.trace_id if ctx is not None else None,
                event_log=self._event_log,
            )
            result = runtime.result
            in_t, out_t = result.input_tokens, result.output_tokens
            self.input_tokens += in_t
            self.output_tokens += out_t
            self.total_tokens += in_t + out_t
            raw = (result.text or "").strip()
            if raw.startswith("```"):
                lines = raw.splitlines()
                raw = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
            data = _parse_json(raw)
            if not isinstance(data, list):
                return [], in_t, out_t
            steps: list[PlanStep] = []
            for i, s in enumerate(data[:3]):
                if not isinstance(s, dict):
                    continue
                steps.append(
                    PlanStep(
                        step_id=str(s.get("step_id", f"r{i + 1}")),
                        description=str(s.get("description", "")),
                        tool_id=s.get("tool_id") or None,
                        args=s.get("args", {}),
                        depends_on=list(s.get("depends_on", [])),
                        success_criteria=str(s.get("success_criteria", "")),
                    )
                )
            return steps, in_t, out_t
        except Exception as exc:  # noqa: BLE001
            logger.warning("AgenticCritic: repair failed: %s", exc)
            return [], 0, 0


# ---------------------------------------------------------------------------
# Execution helpers (inlined — no separate executor class)
# ---------------------------------------------------------------------------


def _compute_waves(steps: list[PlanStep]) -> list[list[PlanStep]]:
    """Group steps into parallel waves. Wave N contains all steps whose
    dependencies are satisfied by waves 0..N-1."""
    done: set[str] = set()
    remaining = list(steps)
    waves: list[list[PlanStep]] = []
    while remaining:
        wave = [s for s in remaining if all(d in done for d in s.depends_on)]
        if not wave:  # cycle guard — fall back to first remaining
            wave = [remaining[0]]
        waves.append(wave)
        for s in wave:
            done.add(s.step_id)
            remaining.remove(s)
    return waves


def _extract_file_paths(step: PlanStep) -> list[str]:
    """Extract file paths from step args for overlap detection."""
    paths: list[str] = []
    for key in ("path", "file_path", "file", "target", "output", "destination", "src", "dest"):
        val = step.args.get(key)
        if isinstance(val, str) and val:
            paths.append(val)
    return paths


def _paths_overlap(left: str, right: str) -> bool:
    """Return True if two paths reference the same or nested locations."""
    from pathlib import PurePosixPath

    lp = PurePosixPath(left)
    rp = PurePosixPath(right)
    # Same path or one is a parent of the other
    try:
        lp.relative_to(rp)
        return True
    except ValueError:
        pass
    try:
        rp.relative_to(lp)
        return True
    except ValueError:
        pass
    return lp == rp


def _split_wave_by_path_overlap(
    steps: list[PlanStep],
) -> list[list[PlanStep]]:
    """Split a wave into sub-waves where no two steps share file paths.

    Steps that touch overlapping paths are serialized into separate sub-waves
    while independent steps remain parallel.
    """
    if len(steps) <= 1:
        return [steps]

    # Group steps by their file paths
    step_paths: dict[str, list[str]] = {}
    for step in steps:
        step_paths[step.step_id] = _extract_file_paths(step)

    # Greedy coloring: assign each step to the earliest sub-wave where
    # its paths don't conflict with any already-placed step.
    sub_waves: list[list[PlanStep]] = []
    sub_wave_paths: list[list[str]] = []

    for step in steps:
        my_paths = step_paths[step.step_id]
        placed = False
        if my_paths:  # only check conflicts if step has file paths
            for i, (sw, sw_paths) in enumerate(zip(sub_waves, sub_wave_paths)):
                conflict = any(_paths_overlap(mp, sp) for mp in my_paths for sp in sw_paths)
                if not conflict:
                    sw.append(step)
                    sw_paths.extend(my_paths)
                    placed = True
                    break
        if not placed:
            # No paths or no conflict-free sub-wave found — either add to
            # first sub-wave (no paths) or create a new one (has paths)
            if not my_paths and sub_waves:
                sub_waves[0].append(step)
            else:
                sub_waves.append([step])
                sub_wave_paths.append(list(my_paths))

    return sub_waves


def _execute_plan(
    plan: Plan,
    ctx: RunContext,
    registry: Any,
    dry_run: bool,
    extra_steps: list[PlanStep] | None,
    max_workers: int = 4,
    callbacks: Any | None = None,
) -> tuple[list[StepArtifact], int]:
    """Returns (artifacts, parallel_step_count)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from brain.kernel.tooling.executor import ToolExecutor

    def _emit_step(step: PlanStep, status: str, wave_idx: int) -> None:
        if callbacks is not None:
            try:
                callbacks.on_step_progress(step.step_id, step.description, status, wave_idx)
            except Exception:
                pass

    executor = ToolExecutor(registry=registry) if registry and not dry_run else None
    all_steps = list(plan.steps) + (extra_steps or [])
    ordered = _topo_sort(all_steps)
    waves = _compute_waves(ordered)

    artifacts: list[StepArtifact] = []
    artifact_by_step: dict[str, StepArtifact] = {}
    parallel_count = 0

    for wave_idx, wave in enumerate(waves):
        blocked, runnable = _partition_blocked_steps(wave, artifact_by_step)
        for artifact in blocked:
            step_obj = next((s for s in wave if s.step_id == artifact.step_id), None)
            if step_obj:
                _emit_step(step_obj, "blocked", wave_idx)
            artifacts.append(artifact)
            artifact_by_step[artifact.step_id] = artifact

        if not runnable:
            continue
        if ctx.budget.remaining_tool_calls() <= 0 and not dry_run:
            for step in runnable:
                _emit_step(step, "blocked", wave_idx)
                artifact = StepArtifact(step_id=step.step_id, ok=False, error="budget exhausted")
                artifacts.append(artifact)
                artifact_by_step[artifact.step_id] = artifact
            continue

        # Split wave into sub-waves to prevent path overlap races
        sub_waves = _split_wave_by_path_overlap(runnable)

        for sub_wave in sub_waves:
            if len(sub_wave) == 1:
                _emit_step(sub_wave[0], "running", wave_idx)
                artifact = _run_step(sub_wave[0], ctx, executor, dry_run)
                _emit_step(sub_wave[0], "completed" if artifact.ok else "failed", wave_idx)
                artifacts.append(artifact)
                artifact_by_step[artifact.step_id] = artifact
            else:
                parallel_count += len(sub_wave)
                for step in sub_wave:
                    _emit_step(step, "running", wave_idx)
                with ThreadPoolExecutor(max_workers=min(max_workers, len(sub_wave))) as pool:
                    futures = {
                        pool.submit(_run_step, s, ctx, executor, dry_run): s for s in sub_wave
                    }
                    for fut in as_completed(futures):
                        step = futures[fut]
                        try:
                            artifact = fut.result()
                        except Exception as exc:  # noqa: BLE001
                            artifact = StepArtifact(
                                step_id=step.step_id, ok=False, error=f"future error: {exc}"
                            )
                        _emit_step(step, "completed" if artifact.ok else "failed", wave_idx)
                        artifacts.append(artifact)
                        artifact_by_step[artifact.step_id] = artifact

    return artifacts, parallel_count


def _partition_blocked_steps(
    wave: list[PlanStep],
    artifact_by_step: dict[str, StepArtifact],
) -> tuple[list[StepArtifact], list[PlanStep]]:
    blocked: list[StepArtifact] = []
    runnable: list[PlanStep] = []
    for step in wave:
        failed_deps: list[str] = []
        missing_deps: list[str] = []
        for dep in step.depends_on:
            artifact = artifact_by_step.get(dep)
            if artifact is None:
                missing_deps.append(dep)
            elif not artifact.ok:
                failed_deps.append(dep)
        if failed_deps or missing_deps:
            details: list[str] = []
            if failed_deps:
                details.append(f"failed dependencies: {', '.join(failed_deps)}")
            if missing_deps:
                details.append(f"missing dependencies: {', '.join(missing_deps)}")
            blocked.append(
                StepArtifact(
                    step_id=step.step_id,
                    ok=False,
                    error="blocked by " + "; ".join(details),
                )
            )
            continue
        runnable.append(step)
    return blocked, runnable


def _run_step(step: PlanStep, ctx: RunContext, executor: Any, dry_run: bool) -> StepArtifact:
    if dry_run:
        return StepArtifact(
            step_id=step.step_id, text_output=f"[dry-run] {step.description}", ok=True
        )
    protocol_violations = _step_protocol_violations(step)
    if protocol_violations:
        return StepArtifact(
            step_id=step.step_id,
            ok=False,
            error="institutional protocol denied execution: " + "; ".join(protocol_violations),
            owner_role=step.owner_role,
        )
    if step.tool_id is None:
        return StepArtifact(
            step_id=step.step_id, text_output=f"[no-tool] {step.description}", ok=True
        )
    if executor is None:
        return StepArtifact(step_id=step.step_id, ok=False, error="no registry configured")
    try:
        result = executor.execute(ctx, step.tool_id, step.args)
        if result.success:
            return StepArtifact(
                step_id=step.step_id, tool_result=result.data, text_output=str(result.data), ok=True
            )
        return StepArtifact(step_id=step.step_id, ok=False, error=result.error_message)
    except Exception as exc:  # noqa: BLE001
        return StepArtifact(step_id=step.step_id, ok=False, error=str(exc))


def _step_protocol_violations(step: PlanStep) -> list[str]:
    settings = get_settings()
    registry = _protocol_registry_for_path(str(settings.control_plane.role_protocol_registry_path))
    return registry.execution_violations(
        step.owner_role,
        DecisionRight.EXECUTE,
        requires_side_effects=bool(step.approval_gate),
    )


def _topo_sort(steps: list[PlanStep]) -> list[PlanStep]:
    id_to_step = {s.step_id: s for s in steps}
    in_degree: dict[str, int] = {s.step_id: 0 for s in steps}
    children: dict[str, list[str]] = {s.step_id: [] for s in steps}
    for s in steps:
        for dep in s.depends_on:
            if dep in id_to_step:
                in_degree[s.step_id] += 1
                children[dep].append(s.step_id)

    queue = [s for s in steps if in_degree[s.step_id] == 0]
    ordered: list[PlanStep] = []
    visited: set[str] = set()
    while queue:
        step = queue.pop(0)
        if step.step_id in visited:
            continue
        visited.add(step.step_id)
        ordered.append(step)
        for c in children.get(step.step_id, []):
            in_degree[c] -= 1
            if in_degree[c] == 0:
                queue.append(id_to_step[c])

    for s in steps:
        if s.step_id not in visited:
            ordered.append(s)
    return ordered


def _synthesize(goal: str, artifacts: list[StepArtifact]) -> str:
    lines = [f"[{a.step_id}] {a.text_output}" for a in artifacts if a.text_output]
    return "\n".join(lines) or f"Goal attempted: {goal}"


def _store_episode(record: AgenticRunRecord, ctx: RunContext) -> None:
    # ── In-process episodic memory ─────────────────────────────────────────
    try:
        from brain.kernel.memory import MemoryBundle

        bundle = MemoryBundle.create(
            trace_id=ctx.trace_id,
            session_id=ctx.session_id or ctx.run_id,
        )
        bundle.episodic.put(
            key=f"agentic.{record.run_id}",
            value=record.model_dump(mode="json"),
            source="agentic_runtime",
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("AgenticRuntime: episodic memory put failed: %s", exc)

    # ── File-based persistence (enables cross-session replay) ──────────────
    try:
        import json as _json

        from brain.config import get_settings

        runs_dir = get_settings().paths.runs_dir
        runs_dir.mkdir(parents=True, exist_ok=True)
        run_file = runs_dir / f"{record.run_id}.json"
        run_file.write_text(_json.dumps(record.model_dump(mode="json"), indent=2), encoding="utf-8")
        logger.debug("AgenticRuntime: persisted run to %s", run_file)
    except Exception as exc:  # noqa: BLE001
        logger.debug("AgenticRuntime: file persistence failed: %s", exc)


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _parse_json(text: str) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{") if "{" in text else text.find("[")
        if start < 0:
            return None
        end = text.rfind("}") + 1 if "{" in text else text.rfind("]") + 1
        try:
            return json.loads(text[start:end])
        except json.JSONDecodeError:
            return None


def _safe_attr(sp: Any, key: str, value: str) -> None:
    try:
        sp.set_attribute(key, value)
    except AttributeError:
        pass
