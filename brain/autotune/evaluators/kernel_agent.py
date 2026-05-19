"""Evaluator for the ``kernel_agent_prompt`` autotune lane.

For each :class:`BenchmarkCase` the evaluator:

  1. Resolves the kernel YAML to load per-case (``case.metadata
     ["kernel_agent_yaml_path"]`` wins, then constructor override, then
     ``spec.mutable_paths[0]`` glob expansion). Different cases can
     target different agents — that's what makes a regression-pack
     across multiple kernel agents meaningful on one lane.
  2. Builds a :class:`ModelCallFn` once per evaluate() call. Resolution
     priority: constructor-injected fn (tests) → env-vars
     (``SB_KERNEL_AGENT_EVAL_PROVIDER`` / ``SB_KERNEL_AGENT_EVAL_MODEL``)
     → ``spec.evaluator_config`` keys → hermetic stub fallback.
  3. Calls ``Runner.run(agent, case.query, model_call_fn=...)`` and
     scores the output against ``expected_outputs`` +
     ``forbidden_properties`` (strict — every check must pass for 1.0).

Real-LLM evaluation is now the default when spec.evaluator_config sets a
``provider`` (or the env override is set). The hermetic stub still kicks
in for tests, dry-runs, and any case where provider construction fails
— the latter is surfaced as a ``provider_unavailable`` guard metric so
operators see why a lane fell back without the run hanging.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Callable

from brain.autotune.evaluators.base import BaseEvaluator
from brain.autotune.schemas import BenchmarkCase, EvaluationCaseDetail, EvaluationResult, LaneSpec


_ENV_PROVIDER = "SB_KERNEL_AGENT_EVAL_PROVIDER"
_ENV_MODEL = "SB_KERNEL_AGENT_EVAL_MODEL"


class KernelAgentEvaluator(BaseEvaluator):
    """Run a kernel YAML agent against benchmark cases and score the outputs."""

    primary_metric_name = "kernel_agent_task_success_rate"

    def __init__(
        self,
        *,
        model_call_fn: Callable[..., Any] | None = None,
        target_yaml_path: str | None = None,
        max_turns: int = 4,
    ) -> None:
        self._explicit_model_call_fn = model_call_fn
        self._target_yaml_path = target_yaml_path
        self._max_turns = max_turns

    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
    ) -> EvaluationResult:
        from brain.kernel.runner import Runner, RunnerConfig
        from brain.kernel.yaml_loader import load_agent_from_yaml

        cases = list(benchmark_cases or [])
        provider_call_fn, provider_info = self._resolve_model_call_fn(spec)

        # Load each unique target agent once and cache — multiple cases
        # may share the same originating agent.
        agent_cache: dict[str, Any] = {}
        agent_errors: dict[str, str] = {}

        details: list[EvaluationCaseDetail] = []
        latencies: list[float] = []
        passed = 0
        any_agent_failed = False

        unresolved_case_targets: list[str] = []

        for case in cases:
            case_target = self._resolve_case_target(
                spec=spec, workspace_root=workspace_root, case=case
            )
            case_start = time.perf_counter()
            output_text = ""
            error: str | None = None
            agent: Any = None

            if case_target is None:
                # The case carries an agent binding we can't safely
                # resolve under workspace_root, OR no binding exists
                # and the lane defaults didn't expand to a real file.
                # Either way: do NOT score against a different agent.
                # Fail the case clean and surface the gap.
                any_agent_failed = True
                bound = (case.metadata or {}).get("kernel_agent_yaml_path")
                if bound:
                    error = (
                        f"case agent binding {bound!r} did not resolve safely under "
                        "workspace_root; refusing to score against a different agent"
                    )
                    unresolved_case_targets.append(str(bound))
                else:
                    error = (
                        "no resolvable kernel agent target (no case binding + "
                        "no operator default + no spec.mutable_paths match)"
                    )
            else:
                agent = self._get_or_load_agent(
                    target=case_target,
                    cache=agent_cache,
                    errors=agent_errors,
                    loader=load_agent_from_yaml,
                )
                if agent is None:
                    any_agent_failed = True
                    error = f"agent load failed: {agent_errors.get(str(case_target), 'unknown')}"
                else:
                    model_call_fn = provider_call_fn or _hermetic_stub_for(case)
                    try:
                        result = asyncio.run(
                            Runner.run(
                                agent,
                                case.query,
                                model_call_fn=model_call_fn,
                                config=RunnerConfig(max_turns=self._max_turns),
                            )
                        )
                        output_text = (
                            str(result.final_output) if result.final_output is not None else ""
                        )
                        if not result.ok:
                            error = result.error or "run produced no output"
                    except Exception as exc:  # noqa: BLE001 — record as case failure  # silent-ok: fail-soft, surface via metric/log elsewhere
                        error = f"runner raised: {exc}"

            latency_ms = round((time.perf_counter() - case_start) * 1000, 3)
            score = _score_case(case=case, output_text=output_text)
            if score >= 1.0:
                passed += 1
            details.append(
                EvaluationCaseDetail(
                    case_id=case.case_id,
                    query=case.query,
                    score=score,
                    latency_ms=latency_ms,
                    output_text=output_text or None,
                    schema_valid=agent is not None,
                    explanation="all expectations met" if score >= 1.0 else "expectations missed",
                    error=error,
                    metadata={
                        "expected_outputs": list(case.expected_outputs),
                        "expected_properties": list(case.expected_properties),
                        "forbidden_properties": list(case.forbidden_properties),
                        "agent_yaml_path": str(case_target) if case_target is not None else None,
                    },
                )
            )
            latencies.append(latency_ms)

        total = max(len(cases), 1)
        primary = round(passed / total, 6) if cases else (1.0 if not any_agent_failed else 0.0)

        return EvaluationResult(
            primary_metric_name=self.primary_metric_name,
            primary_metric_value=primary,
            guard_metrics={
                "schema_valid": not any_agent_failed,
                "p95_latency_ms": round(_p95(latencies), 3),
                "agent_load_error": any_agent_failed,
                "provider_configured": provider_info["configured"],
                "provider_unavailable": provider_info["unavailable"],
                # Bool guard: was any case's per-case agent binding
                # ``metadata["kernel_agent_yaml_path"]`` non-resolvable
                # under workspace_root? When True we refused to score
                # the case against a different file, which means the
                # candidate didn't actually evaluate that case's bound
                # agent. The lane spec declares this as a hard guard so
                # the judge can't accept a "improvement" computed over
                # cases whose target agent was never touched.
                "case_target_unresolved": bool(unresolved_case_targets),
            },
            metadata={
                "pack": pack,
                "case_count": len(cases),
                "provider": provider_info["provider"],
                "provider_model": provider_info["model"],
                "provider_source": provider_info["source"],
                "provider_error": provider_info["error"],
                "agent_load_errors": dict(agent_errors),
                "unresolved_case_targets": list(unresolved_case_targets),
                "case_details": [d.model_dump(mode="json") for d in details],
            },
            case_details=details,
        )

    # ------------------------------------------------------------------
    # model_call_fn resolution
    # ------------------------------------------------------------------

    def _resolve_model_call_fn(
        self, spec: LaneSpec
    ) -> tuple[Callable[..., Any] | None, dict[str, Any]]:
        """Pick the real model_call_fn or fall back to None (→ hermetic).

        Returns ``(model_call_fn, info)``. ``info`` carries telemetry:

        * ``provider`` — resolved provider name, or None.
        * ``model`` — resolved model id, or None.
        * ``source`` — ``"constructor" | "env" | "spec" | "stub"``.
        * ``configured`` — True if any source named a provider.
        * ``unavailable`` — True if a provider was named but the factory
          raised (we fall back to stub and mark this guard).
        * ``error`` — str repr of the factory exception, if any.
        """
        info: dict[str, Any] = {
            "provider": None,
            "model": None,
            "source": "stub",
            "configured": False,
            "unavailable": False,
            "error": None,
        }
        if self._explicit_model_call_fn is not None:
            info.update(source="constructor", configured=True)
            return self._explicit_model_call_fn, info

        spec_cfg = dict(spec.evaluator_config or {})
        env_provider = os.environ.get(_ENV_PROVIDER, "").strip() or None
        env_model = os.environ.get(_ENV_MODEL, "").strip() or None

        provider = env_provider or spec_cfg.get("provider")
        model = env_model or spec_cfg.get("model")
        if not provider:
            return None, info  # hermetic stub path

        info["provider"] = provider
        info["model"] = model
        info["configured"] = True
        info["source"] = "env" if env_provider else "spec"

        # Extract optional pass-throughs from spec config.
        kwargs: dict[str, Any] = {}
        for key in ("tool_choice", "timeout_s", "thinking_budget_tokens", "system_cache_stable"):
            if key in spec_cfg:
                kwargs[key] = spec_cfg[key]
        provider_kwargs = spec_cfg.get("provider_kwargs")
        if isinstance(provider_kwargs, dict):
            kwargs["provider_kwargs"] = provider_kwargs

        try:
            from brain.kernel.providers import build_model_call_fn

            fn = build_model_call_fn(provider, model=model, **kwargs)
            return fn, info
        except Exception as exc:  # noqa: BLE001 — fall back, surface guard.  # silent-ok: fail-soft, surface via metric/log elsewhere
            info["unavailable"] = True
            info["error"] = str(exc)
            return None, info

    # ------------------------------------------------------------------
    # Target resolution
    # ------------------------------------------------------------------

    def _resolve_case_target(
        self, *, spec: LaneSpec, workspace_root: Path, case: BenchmarkCase
    ) -> Path | None:
        """Resolve the kernel YAML path for a single benchmark case.

        Returns ``None`` when no *correct* target can be resolved — caller
        must mark the case as failed-to-load rather than score against a
        different agent.

        Symmetric to :class:`KernelAgentPromptMutationStrategy._resolve_target`:

        * If the case carries ``metadata["kernel_agent_yaml_path"]``,
          that agent **must** be the one we evaluate. Either we can
          safely resolve it under ``workspace_root`` (and we do), or we
          can't (and the case fails). Falling back to a different file
          would silently score an unrelated agent — autotune would then
          accept "improvements" against the wrong YAML, which is worse
          than scoring nothing at all.
        * Only when the case has *no* metadata path (operator-launched
          run with no per-case agent binding) do we fall through to the
          constructor target → spec.mutable_paths defaults.
        """
        from brain.autotune.kernel_agent_mutations import _safe_relative

        case_path = (case.metadata or {}).get("kernel_agent_yaml_path")
        if case_path:
            # Case has a bound agent. Resolve it or fail — NEVER swap to
            # a different file from the spec / constructor.
            safe = _safe_relative(workspace_root=workspace_root, raw=str(case_path))
            if safe is None:
                return None
            return workspace_root / safe

        # No per-case binding → fall back to lane defaults.
        if self._target_yaml_path:
            safe = _safe_relative(workspace_root=workspace_root, raw=str(self._target_yaml_path))
            if safe is not None:
                return workspace_root / safe
        for pattern in spec.mutable_paths:
            if any(token in pattern for token in "*?["):
                matches = sorted(workspace_root.glob(pattern))
                if matches:
                    return matches[0]
            else:
                candidate = workspace_root / pattern
                if candidate.exists():
                    return candidate
        return None

    def _get_or_load_agent(
        self,
        *,
        target: Path,
        cache: dict[str, Any],
        errors: dict[str, str],
        loader: Callable[..., Any],
    ) -> Any:
        key = str(target)
        if key in cache:
            return cache[key]
        if key in errors:
            return None
        try:
            agent = loader(target, strict=False)
            cache[key] = agent
            return agent
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            errors[key] = str(exc)
            return None


def _score_case(*, case: BenchmarkCase, output_text: str) -> float:
    """Score a benchmark case. 1.0 only when every expectation passes.

    The kernel agent evaluator is intentionally strict — partial credit
    blurs the autotune signal because most prompt edits only move one
    rule at a time. A case either fully passes or doesn't.
    """
    checks: list[bool] = []
    lowered = (output_text or "").lower()
    for expected in case.expected_outputs:
        checks.append(str(expected).lower() in lowered)
    for forbidden in case.forbidden_properties:
        checks.append(str(forbidden).lower() not in lowered)
    if not checks:
        # No assertable expectations — treat any non-empty output as pass.
        return 1.0 if output_text else 0.0
    return round(sum(1.0 if c else 0.0 for c in checks) / len(checks), 6)


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return ordered[idx]


def _hermetic_stub_for(case: BenchmarkCase) -> Callable[..., Any]:
    """Build a hermetic model_call_fn for the given benchmark case.

    Returns the first ``expected_outputs`` entry verbatim when present,
    else echoes the query. Used as the default when no real provider
    is wired — keeps tests deterministic and offline.
    """
    from brain.kernel.runner import ModelReply

    canned = case.expected_outputs[0] if case.expected_outputs else case.query

    async def _stub(ctx: Any, agent: Any, items: Any) -> ModelReply:
        return ModelReply(content=str(canned))

    return _stub
