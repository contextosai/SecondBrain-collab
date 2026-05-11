"""Build terminal and JSON reports for autotune lanes."""

from __future__ import annotations

from collections import defaultdict

from brain.autotune.schemas import (
    CandidateRun,
    LaneHealth,
    LaneReport,
    PromotionBundle,
    ResearchSession,
)


def build_lane_report(
    *,
    lane: str,
    runs: list[CandidateRun],
    baseline_primary_value: float | None,
    best_commit: str | None,
    active_benchmark_counts: dict[str, int] | None = None,
    benchmark_source_counts: dict[str, int] | None = None,
    benchmark_origin_counts: dict[str, int] | None = None,
    active_case_origin_counts: dict[str, int] | None = None,
    candidate_status_counts: dict[str, int] | None = None,
    failure_type_counts: dict[str, int] | None = None,
    confirmation_counts: dict[str, int] | None = None,
    benchmark_pressure: dict[str, object] | None = None,
    atman_reflection: dict[str, object] | None = None,
) -> LaneReport:
    kept = [run for run in runs if run.status == "kept"]
    reverted = [run for run in runs if run.status == "reverted"]
    failed = [run for run in runs if run.status in {"failed", "timeout"}]
    best_run = None
    for run in kept:
        if run.primary_metric_value is None:
            continue
        if best_run is None or (best_run.primary_metric_value or 0.0) < run.primary_metric_value:
            best_run = run

    guard_values: dict[str, list[float]] = defaultdict(list)
    for run in runs:
        for key, value in run.guard_metrics.items():
            if isinstance(value, bool):
                guard_values[key].append(1.0 if value else 0.0)
            elif isinstance(value, (int, float)):
                guard_values[key].append(float(value))

    return LaneReport(
        lane=lane,
        baseline_primary_value=baseline_primary_value,
        best_primary_value=best_run.primary_metric_value if best_run else None,
        best_run_id=best_run.run_id if best_run else None,
        best_commit=best_commit,
        kept_count=len(kept),
        reverted_count=len(reverted),
        failed_count=len(failed),
        average_duration_sec=round(sum(run.duration_sec for run in runs) / max(len(runs), 1), 3),
        recent_runs=runs,
        guard_metric_averages={
            key: round(sum(values) / len(values), 6)
            for key, values in sorted(guard_values.items())
            if values
        },
        active_benchmark_counts=active_benchmark_counts or {},
        benchmark_source_counts=benchmark_source_counts or {},
        benchmark_origin_counts=benchmark_origin_counts or {},
        active_case_origin_counts=active_case_origin_counts or {},
        candidate_status_counts=candidate_status_counts or {},
        failure_type_counts=failure_type_counts or {},
        confirmation_required_count=int((confirmation_counts or {}).get("required", 0)),
        confirmation_passed_count=int((confirmation_counts or {}).get("passed", 0)),
        confirmation_failed_count=int((confirmation_counts or {}).get("failed", 0)),
        benchmark_pressure=benchmark_pressure or {},
        atman_reflection=atman_reflection or {},
    )


def render_lane_report(report: LaneReport) -> str:
    lines = [
        f"lane={report.lane}",
        f"baseline={_fmt_metric(report.baseline_primary_value)} best={_fmt_metric(report.best_primary_value)}",  # noqa: E501
        f"best_run_id={report.best_run_id or '-'} best_commit={report.best_commit or '-'}",
        f"kept={report.kept_count} reverted={report.reverted_count} failed={report.failed_count}",
        f"avg_duration_sec={report.average_duration_sec:.3f}",
    ]
    if report.guard_metric_averages:
        for key, value in sorted(report.guard_metric_averages.items()):
            lines.append(f"guard_avg[{key}]={value:.6f}")
    if report.active_benchmark_counts:
        for key, value in sorted(report.active_benchmark_counts.items()):
            lines.append(f"benchmarks[{key}]={value}")
    if report.benchmark_source_counts:
        for key, value in sorted(report.benchmark_source_counts.items()):
            lines.append(f"benchmark_sources[{key}]={value}")
    if report.benchmark_origin_counts:
        for key, value in sorted(report.benchmark_origin_counts.items()):
            lines.append(f"benchmark_origins[{key}]={value}")
    if report.active_case_origin_counts:
        for key, value in sorted(report.active_case_origin_counts.items()):
            lines.append(f"case_origins[{key}]={value}")
    if report.candidate_status_counts:
        for key, value in sorted(report.candidate_status_counts.items()):
            lines.append(f"candidate_status[{key}]={value}")
    if report.failure_type_counts:
        for key, value in sorted(report.failure_type_counts.items()):
            lines.append(f"failure_types[{key}]={value}")
    if report.confirmation_required_count:
        lines.append(
            "confirmation="
            f"{report.confirmation_passed_count}/{report.confirmation_required_count} passed "
            f"failed={report.confirmation_failed_count}"
        )
    if report.benchmark_pressure:
        lines.append(f"benchmark_pressure={report.benchmark_pressure}")
    if report.atman_reflection:
        lines.append(f"atman_reflection={report.atman_reflection}")
    if report.recent_runs:
        lines.append("recent:")
        for run in report.recent_runs:
            lines.append(
                f"- {run.run_id} status={run.status} metric={_fmt_metric(run.primary_metric_value)} "  # noqa: E501
                f"gain={_fmt_metric(run.effective_primary_gain)} files={len(run.files_touched)} "
                f"confirmed={_confirmation_label(run)}"
            )
    return "\n".join(lines)


def render_session_report(session: ResearchSession, *, run_count: int) -> str:
    lines = [
        f"session={session.session_id}",
        f"title={session.title}",
        f"status={session.status} scheduler={session.scheduler} pack={session.pack}",
        f"lanes={','.join(session.lanes)} max_parallel={session.max_parallel}",
        f"runs={run_count}/{session.max_total_runs}",
    ]
    if session.summary:
        lines.append(f"summary={session.summary}")
    return "\n".join(lines)


def render_health_report(health_rows: list[LaneHealth]) -> str:
    lines = []
    for row in health_rows:
        lines.append(
            f"{row.lane} status={row.status} streak={row.failure_streak} "
            f"recent_failure_rate={row.recent_failure_rate:.3f} active_worktrees={row.active_worktrees}"  # noqa: E501
        )
    return "\n".join(lines)


def render_promotion(bundle: PromotionBundle) -> str:
    return "\n".join(
        [
            f"promotion={bundle.promotion_id}",
            f"lane={bundle.lane} run_id={bundle.run_id}",
            f"review_state={bundle.review_state} confirmation={bundle.confirmation_status or '-'} priority={bundle.review_priority:.2f}",  # noqa: E501
            f"commit={bundle.best_commit} parent={bundle.parent_commit}",
            f"metrics_before={bundle.metrics_before}",
            f"metrics_after={bundle.metrics_after}",
        ]
    )


def _fmt_metric(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.6f}"


def _confirmation_label(run: CandidateRun) -> str:
    if run.confirmation_result is None or not run.confirmation_result.triggered:
        return "no"
    return run.confirmation_result.status
