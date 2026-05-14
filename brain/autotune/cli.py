"""Typer registration for `sb autotune`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from brain.autotune.benchmarks import BenchmarkManager
from brain.autotune.experience import HarnessExperienceStore
from brain.autotune.exports import export_status_json
from brain.autotune.ideas import IdeaMemory
from brain.autotune.meta import MetaLearner, build_meta_report
from brain.autotune.orchestrator import SelfImprovementOrchestrator
from brain.autotune.registry import LaneRegistry
from brain.autotune.reporting import (
    render_health_report,
    render_lane_report,
    render_promotion,
    render_session_report,
)
from brain.autotune.review import build_review_artifacts
from brain.autotune.runner import AutotuneRunner
from brain.autotune.self_improve import SelfImprovementPlanner
from brain.autotune.sessions import SessionManager
from brain.autotune.store import AutotuneStore
from brain.cli._factory import _ensure_initialized, console
from brain.db.topology import StateDatabase, resolve_db_path


def register(autotune_app: typer.Typer) -> None:
    lane_app = typer.Typer(help="Lane-oriented reports and status.")
    session_app = typer.Typer(help="Legacy compatibility surface for named research sessions.")
    idea_app = typer.Typer(help="Legacy compatibility surface for research idea memory.")
    benchmark_app = typer.Typer(help="Benchmark growth and curation.")
    cycle_app = typer.Typer(help="Self-improvement cycle records.")
    experience_app = typer.Typer(
        help="Filesystem-backed candidate experience for Meta-Harness-style search."
    )
    promotion_app = typer.Typer(
        help="Legacy compatibility surface for human-gated promotion bundles."
    )
    review_app = typer.Typer(
        help="Legacy compatibility surface for static local review/control-plane artifacts."
    )
    autotune_app.add_typer(lane_app, name="lane")
    autotune_app.add_typer(session_app, name="session")
    autotune_app.add_typer(idea_app, name="idea")
    autotune_app.add_typer(benchmark_app, name="benchmark")
    autotune_app.add_typer(cycle_app, name="cycle")
    autotune_app.add_typer(experience_app, name="experience")
    autotune_app.add_typer(promotion_app, name="promotion")
    autotune_app.add_typer(review_app, name="review")

    @autotune_app.command("list")
    def autotune_list(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show all available autotune lane specs."""
        registry = LaneRegistry()
        rows = [
            {
                "name": spec.name,
                "kind": spec.kind,
                "enabled": spec.enabled,
                "evaluator": spec.evaluator,
                "mutable_paths": spec.mutable_paths,
                "max_parallel_workers": spec.max_parallel_workers,
            }
            for spec in registry.list()
        ]
        if json_out:
            typer.echo(json.dumps(rows, indent=2))
            return
        for row in rows:
            console.print(
                f"{row['name']} kind={row['kind']} enabled={row['enabled']} "
                f"evaluator={row['evaluator']} parallel={row['max_parallel_workers']} "
                f"mutable={','.join(row['mutable_paths'])}"
            )

    @autotune_app.command("validate")
    def autotune_validate(
        lane: str = typer.Argument(..., help="Lane name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Validate lane wiring, paths, and git safety preconditions."""
        runner = _runner()
        result = runner.validate(lane)
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
        else:
            console.print(json.dumps(payload, indent=2))
        if not result.ok:
            raise typer.Exit(1)

    @autotune_app.command("run")
    def autotune_run(
        lane: str = typer.Argument(..., help="Lane name"),
        attempts: int | None = typer.Option(
            None, "--attempts", min=1, help="Override max attempts"
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Avoid git mutation; use a temp copy instead"
        ),
        resume: bool = typer.Option(
            False, "--resume", help="Start from last accepted commit for this lane"
        ),
        idea: str | None = typer.Option(
            None, "--idea", help="Optional hint to bias candidate ordering"
        ),
        parallel: int | None = typer.Option(None, "--parallel", min=1, help="Parallel workers"),
        pack: str = typer.Option("core", "--pack", help="Benchmark pack to run"),
        session_id: str | None = typer.Option(
            None, "--session", help="Attach runs to a research session"
        ),
        ignore_pause: bool = typer.Option(
            False,
            "--ignore-pause",
            help="Allow an operator-driven run to bypass temporary lane pause state",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run the constrained optimization loop for one lane."""
        result = _runner().run(
            lane=lane,
            attempts_override=attempts,
            dry_run=dry_run,
            resume=resume,
            idea=idea,
            parallel_override=parallel,
            pack=pack,
            session_id=session_id,
            ignore_pause=ignore_pause,
        )
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @autotune_app.command("report")
    def autotune_report(
        lane: str = typer.Argument(..., help="Lane name"),
        last: int = typer.Option(10, "--last", min=1, help="How many recent attempts to include"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show recent history and aggregate report for one lane."""
        report = _store().build_report(lane=lane, last=last)
        if json_out:
            typer.echo(report.model_dump_json(indent=2))
            return
        console.print(render_lane_report(report))

    @experience_app.command("list")
    def experience_list(
        lane: str = typer.Argument(..., help="Lane name"),
        limit: int = typer.Option(10, "--limit", min=1, help="Maximum records to show"),
        query: str | None = typer.Option(None, "--query", help="Filter by text"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List full-history candidate experience artifacts for one lane."""
        store = _experience_store()
        records = (
            store.search_records(lane=lane, query=query, limit=limit)
            if query
            else store.list_records(lane=lane, limit=limit)
        )
        payload = [record.compact() for record in records]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not records:
            console.print(f"[yellow]No experience records for lane:[/yellow] {lane}")
            return
        for record in records:
            metric = (
                f"{record.primary_metric_value:.4f}"
                if record.primary_metric_value is not None
                else "-"
            )
            console.print(
                f"{record.run_id} status={record.status} "
                f"{record.primary_metric_name}={metric} "
                f"artifact={record.artifact_dir}"
            )

    @experience_app.command("frontier")
    def experience_frontier(
        lane: str = typer.Argument(..., help="Lane name"),
        limit: int = typer.Option(10, "--limit", min=1, help="Maximum records to show"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the accuracy/cost Pareto frontier for one lane."""
        spec = LaneRegistry().get(lane)
        records = _experience_store().pareto_frontier(
            lane=lane,
            primary_direction=spec.metric.direction,
            limit=limit,
        )
        payload = [record.compact() for record in records]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not records:
            console.print(f"[yellow]No frontier records for lane:[/yellow] {lane}")
            return
        for record in records:
            metric = (
                f"{record.primary_metric_value:.4f}"
                if record.primary_metric_value is not None
                else "-"
            )
            console.print(
                f"{record.run_id} {record.primary_metric_name}={metric} "
                f"costs={record.cost_metrics} artifact={record.artifact_dir}"
            )

    @experience_app.command("show")
    def experience_show(
        lane: str = typer.Argument(..., help="Lane name"),
        run_id: str = typer.Argument(..., help="Autotune run id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one candidate experience manifest and artifact paths."""
        record = _experience_store().get_record(lane=lane, run_id=run_id)
        if record is None:
            console.print(f"[red]Unknown experience record:[/red] {lane}/{run_id}")
            raise typer.Exit(1)
        payload = record.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @experience_app.command("context")
    def experience_context(
        lane: str = typer.Argument(..., help="Lane name"),
        limit: int = typer.Option(8, "--limit", min=1, help="Maximum records per group"),
        json_out: bool = typer.Option(True, "--json", help="Output JSON"),
    ) -> None:
        """Render the proposer context assembled from full-history artifacts."""
        spec = LaneRegistry().get(lane)
        payload = _experience_store().build_proposer_context(
            lane=lane,
            primary_direction=spec.metric.direction,
            limit=limit,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @lane_app.command("report")
    def autotune_lane_report(
        lane: str = typer.Argument(..., help="Lane name"),
        last: int = typer.Option(10, "--last", min=1, help="How many recent attempts to include"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Alias for `sb autotune report`."""
        report = _store().build_report(lane=lane, last=last)
        if json_out:
            typer.echo(report.model_dump_json(indent=2))
            return
        console.print(render_lane_report(report))

    @autotune_app.command("diff")
    def autotune_diff(
        run_id: str = typer.Argument(..., help="Candidate run id"),
    ) -> None:
        """Print the stored diff for a prior autotune attempt."""
        run = _store().get_run(run_id)
        if run is None:
            console.print(f"[red]Unknown autotune run:[/red] {run_id}")
            raise typer.Exit(1)
        if not run.diff_text:
            console.print("[yellow]No diff artifact stored for this run.[/yellow]")
            return
        console.print(run.diff_text, markup=False)

    @autotune_app.command("bench")
    def autotune_bench(
        lane: str = typer.Argument(..., help="Lane name"),
        pack: str = typer.Option("core", "--pack", help="Benchmark pack"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run the evaluator only without proposing any mutation."""
        result = _runner().bench(lane, pack=pack)
        if json_out:
            typer.echo(result.model_dump_json(indent=2))
            return
        console.print(result.model_dump_json(indent=2))

    @autotune_app.command("status")
    def autotune_status(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show machine-friendly status across lanes, sessions, and promotions."""
        status = _store().build_status()
        lane_summaries = {
            row.lane: {
                "benchmark_sources": _store().benchmark_candidate_source_counts(row.lane),
                "benchmark_origins": _store().benchmark_candidate_origin_counts(row.lane),
                "failure_types": _store().benchmark_candidate_failure_counts(row.lane),
                "confirmation": _store().confirmation_counts(row.lane),
            }
            for row in status.lanes
        }
        if json_out:
            payload = status.model_dump(mode="json")
            payload["lane_summaries"] = lane_summaries
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"lanes={len(status.lanes)} sessions={len(status.sessions)} "
            f"promotions={len(status.promotions)} active_worktrees={len(status.active_worktrees)}"
        )
        for lane, summary in sorted(lane_summaries.items()):
            console.print(
                f"{lane} sources={summary['benchmark_sources']} "
                f"origins={summary['benchmark_origins']} "
                f"failure_types={summary['failure_types']} confirmation={summary['confirmation']}"
            )

    @autotune_app.command("health")
    def autotune_health(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show lane health and circuit-breaker state."""
        rows = _store().list_lane_health()
        payload = [
            {
                **row.model_dump(mode="json"),
                "benchmark_sources": _store().benchmark_candidate_source_counts(row.lane),
                "benchmark_origins": _store().benchmark_candidate_origin_counts(row.lane),
                "failure_types": _store().benchmark_candidate_failure_counts(row.lane),
                "confirmation": _store().confirmation_counts(row.lane),
            }
            for row in rows
        ]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(render_health_report(rows))
        for item in payload:
            console.print(
                f"{item['lane']} benchmark_sources={item['benchmark_sources']} "
                f"benchmark_origins={item['benchmark_origins']} "
                f"failure_types={item['failure_types']} confirmation={item['confirmation']}"
            )

    @autotune_app.command("export")
    def autotune_export(
        json_out: bool = typer.Option(True, "--json", help="Output JSON file path"),
    ) -> None:
        """Write a dashboard JSON snapshot under the autotune artifacts root."""
        settings = _ensure_initialized()
        output_path = (
            settings.paths.state_dir / "artifacts" / "autotune" / "dashboards" / "status.json"
        )
        export_status_json(store=_store(), output_path=output_path)
        if json_out:
            typer.echo(json.dumps({"path": str(output_path)}, indent=2))
            return
        console.print(str(output_path))

    @session_app.command("create")
    def session_create(
        title: str = typer.Argument(..., help="Session title"),
        lane: list[str] = typer.Option([], "--lane", help="Lane to include; repeatable"),
        objective: str | None = typer.Option(None, "--objective", help="Research objective"),
        scheduler: str = typer.Option("priority", "--scheduler", help="Scheduler name"),
        max_duration_sec: int = typer.Option(1800, "--max-duration-sec", min=1),
        max_total_runs: int = typer.Option(6, "--max-total-runs", min=1),
        pack: str = typer.Option("smoke", "--pack", help="Initial benchmark pack"),
        max_parallel: int = typer.Option(1, "--max-parallel", min=1),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a named research session (legacy compatibility surface)."""
        lanes = lane or [spec.name for spec in LaneRegistry().list() if spec.enabled]
        session = _session_manager().create(
            title=title,
            lanes=lanes,
            objective=objective,
            scheduler=scheduler,
            max_duration_sec=max_duration_sec,
            max_total_runs=max_total_runs,
            pack=pack,
            max_parallel=max_parallel,
        )
        if json_out:
            typer.echo(session.model_dump_json(indent=2))
            return
        console.print(session.model_dump_json(indent=2))

    @session_app.command("run")
    def session_run(
        session_id: str = typer.Argument(..., help="Session id"),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Use temp copies instead of git worktrees"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run a named research session until its budget is exhausted (legacy compatibility surface)."""  # noqa: E501
        session = _session_manager().run(session_id=session_id, runner=_runner(), dry_run=dry_run)
        payload = session.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            render_session_report(
                session, run_count=len(_store().list_runs(session_id=session_id, limit=5000))
            )
        )

    @session_app.command("list")
    def session_list(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List recent research sessions (legacy compatibility surface)."""
        sessions = _store().list_sessions()
        if json_out:
            typer.echo(json.dumps([item.model_dump(mode="json") for item in sessions], indent=2))
            return
        for session in sessions:
            console.print(
                render_session_report(
                    session,
                    run_count=len(_store().list_runs(session_id=session.session_id, limit=5000)),
                )
            )

    @session_app.command("report")
    def session_report(
        session_id: str = typer.Argument(..., help="Session id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Report status for one research session (legacy compatibility surface)."""
        session = _store().get_session(session_id)
        if session is None:
            raise typer.Exit(1)
        payload = {
            "session": session.model_dump(mode="json"),
            "runs": [
                item.model_dump(mode="json")
                for item in _store().list_runs(session_id=session_id, limit=100)
            ],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(render_session_report(session, run_count=len(payload["runs"])))

    @idea_app.command("list")
    def idea_list(
        lane: str | None = typer.Option(None, "--lane", help="Lane filter"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List remembered research ideas (legacy compatibility surface)."""
        ideas = _store().list_ideas(lane=lane)
        if json_out:
            typer.echo(json.dumps([item.model_dump(mode="json") for item in ideas], indent=2))
            return
        for item in ideas:
            console.print(
                f"{item.idea_id} lane={item.lane} status={item.status} title={item.title}"
            )

    @idea_app.command("add")
    def idea_add(
        lane: str = typer.Argument(..., help="Lane name"),
        title: str = typer.Argument(..., help="Short idea title"),
        hypothesis: str = typer.Option(..., "--hypothesis", help="What should improve"),
        expected_effect: str | None = typer.Option(
            None, "--expected-effect", help="Expected effect"
        ),
        mutation_strategy: str = typer.Option("manual", "--mutation-strategy"),
        target_file: list[str] = typer.Option([], "--target-file", help="Target file; repeatable"),
        source: str = typer.Option("human", "--source", help="Idea source"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Add a research idea to idea memory (legacy compatibility surface)."""
        record = _idea_memory().add(
            lane=lane,
            source=source,
            title=title,
            hypothesis=hypothesis,
            expected_effect=expected_effect,
            mutation_strategy=mutation_strategy,
            target_files=target_file,
        )
        if json_out:
            typer.echo(record.model_dump_json(indent=2))
            return
        console.print(record.model_dump_json(indent=2))

    @idea_app.command("show")
    def idea_show(
        idea_id: str = typer.Argument(..., help="Idea id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one idea record (legacy compatibility surface)."""
        idea = _store().get_idea(idea_id)
        if idea is None:
            raise typer.Exit(1)
        if json_out:
            typer.echo(idea.model_dump_json(indent=2))
            return
        console.print(idea.model_dump_json(indent=2))

    @idea_app.command("promote")
    def idea_promote(
        idea_id: str = typer.Argument(..., help="Idea id"),
    ) -> None:
        """Mark an idea as ready for sampling (legacy compatibility surface)."""
        idea = _idea_memory().mark_status(idea_id, status="proposed")
        console.print(idea.model_dump_json(indent=2))

    @idea_app.command("reject")
    def idea_reject(
        idea_id: str = typer.Argument(..., help="Idea id"),
    ) -> None:
        """Reject an idea after review (legacy compatibility surface)."""
        idea = _idea_memory().mark_status(idea_id, status="rejected")
        console.print(idea.model_dump_json(indent=2))

    @benchmark_app.command("list")
    def benchmark_list(
        lane: str = typer.Argument(..., help="Lane name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List promoted benchmark cases for a lane."""
        cases = _store().list_benchmark_cases(lane=lane, active_only=True)
        if json_out:
            typer.echo(json.dumps([case.model_dump(mode="json") for case in cases], indent=2))
            return
        for case in cases:
            console.print(
                f"{case.case_id} pack={case.pack} severity={case.severity} query={case.query}"
            )

    @benchmark_app.command("ingest")
    def benchmark_ingest(
        lane: str = typer.Argument(..., help="Lane name"),
        run_id: str = typer.Option(..., "--run-id", help="Source autotune run id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Harvest benchmark candidates from a prior run artifact."""
        run = _store().get_run(run_id)
        if run is None:
            raise typer.Exit(1)
        candidates = _benchmark_manager().ingest_from_run(lane=lane, run=run)
        if json_out:
            typer.echo(json.dumps([item.model_dump(mode="json") for item in candidates], indent=2))
            return
        for item in candidates:
            console.print(f"{item.candidate_id} status={item.status} severity={item.severity}")

    @benchmark_app.command("ingest-from-repl")
    def benchmark_ingest_from_repl(
        lane: str = typer.Argument(..., help="Lane name"),
        session_id: str | None = typer.Option(
            None, "--session-id", help="Specific chat session id"
        ),
        limit: int = typer.Option(25, "--limit", min=1, help="How many recent sessions to inspect"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Harvest benchmark candidates from persisted chat transcripts and tool traces."""
        candidates = _benchmark_manager().ingest_from_repl(
            lane=lane, session_id=session_id, limit=limit
        )
        if json_out:
            typer.echo(json.dumps([item.model_dump(mode="json") for item in candidates], indent=2))
            return
        for item in candidates:
            console.print(
                f"{item.candidate_id} source={item.source_type} failure={item.failure_type} "
                f"severity={item.severity} query={item.query}"
            )

    @benchmark_app.command("ingest-from-events")
    def benchmark_ingest_from_events(
        lane: str = typer.Argument(..., help="Lane name"),
        session_id: str | None = typer.Option(None, "--session-id", help="Specific session id"),
        limit: int = typer.Option(50, "--limit", min=1, help="How many recent events to inspect"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Harvest benchmark candidates from persisted canonical event rows."""
        candidates = _benchmark_manager().ingest_from_events(
            lane=lane, session_id=session_id, limit=limit
        )
        if json_out:
            typer.echo(json.dumps([item.model_dump(mode="json") for item in candidates], indent=2))
            return
        for item in candidates:
            console.print(
                f"{item.candidate_id} source={item.source_type} failure={item.failure_type} "
                f"severity={item.severity} query={item.query}"
            )

    @benchmark_app.command("show")
    def benchmark_show(
        candidate_id: str = typer.Argument(..., help="Benchmark candidate id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one benchmark candidate including provenance."""
        candidate = _benchmark_manager().show(candidate_id)
        if json_out:
            typer.echo(candidate.model_dump_json(indent=2))
            return
        console.print(candidate.model_dump_json(indent=2))

    @benchmark_app.command("triage")
    def benchmark_triage(
        lane: str = typer.Argument(..., help="Lane name"),
        status: str = typer.Option("triaged", "--status", help="New status"),
        source: str | None = typer.Option(None, "--source", help="Optional source_type filter"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Bulk-triage proposed candidates for one lane."""
        manager = _benchmark_manager()
        updated = [
            manager.triage(candidate.candidate_id, status=status)
            for candidate in _store().list_benchmark_candidates(
                lane=lane,
                statuses=["pending_triage", "proposed"],
                source_type=source,
                limit=50,
            )
        ]
        _refresh_review_artifacts()
        if json_out:
            typer.echo(json.dumps([item.model_dump(mode="json") for item in updated], indent=2))
            return
        for item in updated:
            console.print(f"{item.candidate_id} -> {item.status}")

    @benchmark_app.command("enrich")
    def benchmark_enrich(
        candidate_id: str = typer.Argument(..., help="Benchmark candidate id"),
        expected_property: list[str] = typer.Option([], "--expected-property"),
        forbidden_property: list[str] = typer.Option([], "--forbidden-property"),
        expected_tool: list[str] = typer.Option([], "--expected-tool"),
        allowed_tool: list[str] = typer.Option([], "--allowed-tool"),
        forbidden_tool: list[str] = typer.Option([], "--forbidden-tool"),
        expected_output: list[str] = typer.Option([], "--expected-output"),
        expected_ref: list[str] = typer.Option([], "--expected-ref"),
        expected_route: str | None = typer.Option(None, "--expected-route"),
        output_schema: str | None = typer.Option(None, "--output-schema"),
        difficulty_score: float | None = typer.Option(None, "--difficulty-score"),
        pack_suggestion: list[str] = typer.Option([], "--pack-suggestion"),
        notes: str | None = typer.Option(None, "--notes"),
        decided_by: str = typer.Option("manual", "--by"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Enrich a benchmark candidate with operator-supplied expectations."""
        candidate = _benchmark_manager().enrich(
            candidate_id,
            expected_properties=expected_property,
            forbidden_properties=forbidden_property,
            expected_tools=expected_tool,
            allowed_tools=allowed_tool,
            forbidden_tools=forbidden_tool,
            expected_outputs=expected_output,
            expected_refs=expected_ref,
            expected_route=expected_route,
            output_schema=output_schema,
            difficulty_score=difficulty_score,
            review_notes=notes,
            pack_suggestions=pack_suggestion,
            decided_by=decided_by,
        )
        _refresh_review_artifacts()
        if json_out:
            typer.echo(candidate.model_dump_json(indent=2))
            return
        console.print(candidate.model_dump_json(indent=2))

    @benchmark_app.command("reject")
    def benchmark_reject(
        candidate_id: str = typer.Argument(..., help="Benchmark candidate id"),
        notes: str | None = typer.Option(None, "--notes"),
        decided_by: str = typer.Option("manual", "--by"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Reject a benchmark candidate during human triage."""
        candidate = _benchmark_manager().reject(
            candidate_id, review_notes=notes, decided_by=decided_by
        )
        _refresh_review_artifacts()
        if json_out:
            typer.echo(candidate.model_dump_json(indent=2))
            return
        console.print(candidate.model_dump_json(indent=2))

    @benchmark_app.command("duplicate")
    def benchmark_duplicate(
        candidate_id: str = typer.Argument(..., help="Benchmark candidate id"),
        other_candidate_id: str = typer.Option(..., "--of", help="Canonical duplicate target"),
        notes: str | None = typer.Option(None, "--notes"),
        decided_by: str = typer.Option("manual", "--by"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Mark one benchmark candidate as a duplicate of another."""
        candidate = _benchmark_manager().mark_duplicate(
            candidate_id,
            duplicate_of=other_candidate_id,
            review_notes=notes,
            decided_by=decided_by,
        )
        _refresh_review_artifacts()
        if json_out:
            typer.echo(candidate.model_dump_json(indent=2))
            return
        console.print(candidate.model_dump_json(indent=2))

    @benchmark_app.command("promote")
    def benchmark_promote(
        case_id: str = typer.Argument(..., help="Benchmark candidate id"),
        pack: str = typer.Option("recent_failures", "--pack", help="Target pack"),
        force: bool = typer.Option(
            False,
            "--force",
            help="Promote despite incomplete harness-grade validation; records audit metadata.",
        ),
        decided_by: str = typer.Option("manual", "--by", help="Reviewer or automation id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Promote a triaged benchmark candidate into an active benchmark case."""
        case = _benchmark_manager().promote(case_id, pack=pack, force=force, decided_by=decided_by)
        _refresh_review_artifacts()
        if json_out:
            typer.echo(case.model_dump_json(indent=2))
            return
        console.print(case.model_dump_json(indent=2))

    @benchmark_app.command("report")
    def benchmark_report(
        lane: str = typer.Argument(..., help="Lane name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Report benchmark queue and active pack counts."""
        report = _benchmark_manager().report(lane)
        if json_out:
            typer.echo(json.dumps(report, indent=2))
            return
        console.print(json.dumps(report, indent=2))

    @benchmark_app.command("unresolved")
    def benchmark_unresolved(
        lane: str | None = typer.Option(None, "--lane", help="Optional lane filter"),
        limit: int = typer.Option(100, "--limit", min=1, max=500, help="Candidates to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List benchmark pressure sources not closed by self-improvement."""
        candidates = _benchmark_manager().unresolved(lane=lane, limit=limit)
        if json_out:
            typer.echo(json.dumps([item.model_dump(mode="json") for item in candidates], indent=2))
            return
        for item in candidates:
            console.print(
                f"{item.candidate_id} lane={item.lane} status={item.status} "
                f"resolution={item.resolution_status} severity={item.severity} "
                f"query={item.query}"
            )

    @benchmark_app.command("karma-enrich")
    def benchmark_karma_enrich(
        lane: str = typer.Option(None, "--lane", help="Lane to enrich (omit for all lanes)"),
        candidate_id: str = typer.Option(
            None,
            "--candidate-id",
            help="Enrich one specific karma candidate; overrides --lane",
        ),
        limit: int = typer.Option(
            50, "--limit", min=1, help="Max candidates to enrich in one pass"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Heuristically enrich karma-derived BenchmarkCandidates.

        Reads each candidate's stored regret lesson, matches against
        the prompt-evaluator's controlled vocabulary
        (use_local_context / clarify_before_write / complete_answer /
        ...), and applies the resulting expected_properties /
        forbidden_properties / expected_tools via the BenchmarkManager.

        Skips operator-curated candidates (no karma_action_id in
        metadata) so manual curation is never overwritten.
        """
        from brain.autotune.karma_enrichment import (
            enrich_karma_candidate,
            enrich_pending_karma_candidates,
        )

        manager = _benchmark_manager()
        if candidate_id:
            candidate = manager.show(candidate_id)
            updated = enrich_karma_candidate(candidate, manager=manager)
            payload = [updated.model_dump(mode="json")]
        else:
            updates = enrich_pending_karma_candidates(manager=manager, lane=lane, limit=limit)
            payload = [c.model_dump(mode="json") for c in updates]

        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"Enriched {len(payload)} karma candidate(s)"
            + (f" on lane={lane}" if lane else " across all lanes")
        )
        for item in payload:
            console.print(
                f"  {item['candidate_id']}  status={item['status']}  "
                f"expected={item.get('expected_properties', [])}  "
                f"forbidden={item.get('forbidden_properties', [])}"
            )

    @promotion_app.command("list")
    def promotion_list(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List promotion bundles awaiting human review."""
        bundles = _store().list_promotion_bundles()
        if json_out:
            typer.echo(json.dumps([item.model_dump(mode="json") for item in bundles], indent=2))
            return
        for bundle in bundles:
            console.print(render_promotion(bundle))

    @promotion_app.command("show")
    def promotion_show(
        promotion_id: str = typer.Argument(..., help="Promotion id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one promotion bundle."""
        bundle = _store().get_promotion_bundle(promotion_id)
        if bundle is None:
            raise typer.Exit(1)
        if json_out:
            typer.echo(bundle.model_dump_json(indent=2))
            return
        console.print(render_promotion(bundle))

    @promotion_app.command("approve")
    def promotion_approve(
        promotion_id: str = typer.Argument(..., help="Promotion id"),
        notes: str | None = typer.Option(None, "--notes"),
        decided_by: str = typer.Option("manual", "--by"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Approve a promotion bundle for human handoff."""
        bundle = _store().decide_promotion(
            promotion_id,
            review_state="approved",
            decided_by=decided_by,
            decision_notes=notes,
        )
        _refresh_review_artifacts()
        if json_out:
            typer.echo(bundle.model_dump_json(indent=2))
            return
        console.print(render_promotion(bundle))

    @promotion_app.command("reject")
    def promotion_reject(
        promotion_id: str = typer.Argument(..., help="Promotion id"),
        notes: str | None = typer.Option(None, "--notes"),
        decided_by: str = typer.Option("manual", "--by"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Reject a promotion bundle."""
        bundle = _store().decide_promotion(
            promotion_id,
            review_state="rejected",
            decided_by=decided_by,
            decision_notes=notes,
        )
        _refresh_review_artifacts()
        if json_out:
            typer.echo(bundle.model_dump_json(indent=2))
            return
        console.print(render_promotion(bundle))

    @promotion_app.command("defer")
    def promotion_defer(
        promotion_id: str = typer.Argument(..., help="Promotion id"),
        notes: str | None = typer.Option(None, "--notes"),
        decided_by: str = typer.Option("manual", "--by"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Defer a promotion bundle for later review."""
        bundle = _store().decide_promotion(
            promotion_id,
            review_state="deferred",
            decided_by=decided_by,
            decision_notes=notes,
        )
        _refresh_review_artifacts()
        if json_out:
            typer.echo(bundle.model_dump_json(indent=2))
            return
        console.print(render_promotion(bundle))

    @review_app.command("build")
    def review_build(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Build static local review artifacts for promotions, benchmarks, and lane health."""
        payload = _refresh_review_artifacts()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @review_app.command("open")
    def review_open(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Print the local review index path."""
        path = _review_root() / "index.html"
        if not path.exists():
            _refresh_review_artifacts()
        payload = {"path": str(path)}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(str(path))

    @cycle_app.command("show")
    def cycle_show(
        cycle_id: str = typer.Argument(..., help="Self-improvement cycle id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one self-improvement cycle with target-bound lineage."""
        cycle = _store().get_self_improvement_cycle(cycle_id)
        if cycle is None:
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(cycle, indent=2))
            return
        console.print(json.dumps(cycle, indent=2))

    @autotune_app.command("meta")
    def autotune_meta(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show cross-lane meta evaluation summary."""
        payload = build_meta_report(store=_store())
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(json.dumps(payload, indent=2))

    @autotune_app.command("self-diagnose")
    def autotune_self_diagnose(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Scan all signal sources and list ranked self-improvement targets.

        Reads karma regrets, autotune failure rates, grounded trajectory scores,
        environment episode scores, Sankalpa goal progress, and stalled prior
        self-improvement cycles, plus benchmark candidate backlog, to surface
        the highest-priority lanes to improve.
        """
        settings = _ensure_initialized()
        planner = SelfImprovementPlanner(
            antahkarana_db=getattr(settings.paths, "antahkarana_db_path", None),
            autotune_store=_store(),
            grounded_db=_grounded_db_path(settings),
            environment_db=_environment_db_path(settings),
        )
        targets = planner.scan()
        payload = [
            {
                "rank": i + 1,
                "lane": t.lane,
                "signal_type": t.signal_type,
                "domain": t.domain,
                "priority": round(t.priority, 4),
                "rationale": t.rationale,
                "suggested_mutation": t.suggested_mutation,
                "evidence": t.evidence,
                "related_goal_id": t.related_goal_id,
            }
            for i, t in enumerate(targets)
        ]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not payload:
            console.print("[green]No improvement targets found — system looks healthy.[/green]")
            return
        console.print(f"[bold]Found {len(payload)} improvement target(s):[/bold]")
        for row in payload:
            console.print(
                f"  #{row['rank']} lane=[cyan]{row['lane']}[/cyan] "
                f"signal={row['signal_type']} priority={row['priority']:.2f}\n"
                f"     {row['rationale']}"
            )

    @autotune_app.command("meta-learn")
    def autotune_meta_learn(
        write_chitta: bool = typer.Option(
            True,
            "--write-chitta/--no-chitta",
            help="Store learned priors as Chitta procedural memories",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Extract mutation strategy priors from run history.

        Determines which mutation strategies have the highest promotion rate
        per lane and optionally persists them as Chitta procedural memories
        so the Antahkarana stack can inform future decisions.
        """
        learner = MetaLearner(_store())
        patterns = learner.winning_patterns()
        written = 0
        if write_chitta:
            runner = _runner()
            try:
                written = learner.store_as_chitta_memory(runner.antahkarana)
            except Exception as exc:
                console.print(f"[yellow]Warning: could not write to Chitta: {exc}[/yellow]")
        payload = {"patterns": patterns, "chitta_memories_written": written}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not patterns:
            console.print(
                "[yellow]No strategy patterns found yet — run more autotune experiments first.[/yellow]"  # noqa: E501
            )
            return
        console.print(
            f"[bold]Learned {len(patterns)} strategy pattern(s)[/bold] (wrote {written} Chitta memories):"  # noqa: E501
        )
        for p in patterns:
            console.print(
                f"  lane=[cyan]{p['lane']}[/cyan] strategy={p['strategy']} "
                f"promotion_rate={p['promotion_rate']:.0%} "
                f"avg_gain={p['avg_gain']:.4f} "
                f"(n={p['attempts']})"
            )

    @autotune_app.command("improve")
    def autotune_improve(
        lane: str | None = typer.Option(
            None, "--lane", help="Pin a specific lane instead of auto-selecting"
        ),
        max_lanes: int = typer.Option(
            1, "--max-lanes", min=1, help="Maximum distinct lanes to run"
        ),
        pack: str = typer.Option("smoke", "--pack", help="Benchmark pack for autotune runs"),
        ignore_pause: bool = typer.Option(
            False,
            "--ignore-pause",
            help="Allow an operator-driven cycle to bypass temporary lane pause state",
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Diagnose and seed ideas but do not execute runs"
        ),
        explain_plan: bool = typer.Option(
            False,
            "--explain-plan",
            help="Show target-bound packs and replay obligations without mutating state",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run one full self-improvement cycle.

        Diagnoses weaknesses → seeds ideas → registers Sankalpa goals →
        advances meta-learning → executes targeted autotune run(s) →
        advances goal progress.

        Use --dry-run to see the plan without executing any git mutations.
        """
        settings = _ensure_initialized()
        runner = _runner()
        orch = SelfImprovementOrchestrator(
            runner=runner,
            antahkarana_db=getattr(settings.paths, "antahkarana_db_path", None),
            grounded_db=_grounded_db_path(settings),
            environment_db=_environment_db_path(settings),
        )
        if explain_plan:
            payload = orch.explain_plan(max_lanes=max_lanes, pack=pack, pin_lane=lane)
            if json_out:
                typer.echo(json.dumps(payload, indent=2))
                return
            console.print(json.dumps(payload, indent=2))
            return
        result = orch.cycle(
            dry_run=dry_run,
            max_lanes=max_lanes,
            pack=pack,
            pin_lane=lane,
            ignore_pause=ignore_pause,
        )
        payload = result.to_dict()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]Self-improvement cycle [cyan]{result.cycle_id}[/cyan] complete[/bold]"
            + (" [yellow](dry-run)[/yellow]" if result.dry_run else "")
        )
        console.print(f"  Targets found:     {result.targets_found}")
        console.print(f"  Ideas seeded:      {result.ideas_seeded}")
        console.print(f"  Benchmark cases:   {result.benchmark_candidates_seeded}")
        console.print(f"  Goals registered:  {len(result.goals_registered)}")
        console.print(f"  Chitta memories:   {result.meta_memories_written}")
        console.print(f"  Runs executed:     {len(result.runs_executed)}")
        console.print(f"  Goals advanced:    {result.goals_advanced}")
        for run in result.runs_executed:
            status = run.get("status", "?")
            console.print(
                f"    lane=[cyan]{run.get('lane')}[/cyan] status={status} "
                f"promoted={run.get('promoted', '-')}"
            )
        if result.errors:
            for err in result.errors:
                console.print(f"  [yellow]warn:[/yellow] {err}")


def _grounded_db_path(settings: Any) -> Path | None:
    """Resolve the grounded trajectories DB path from settings."""
    state_dir = getattr(settings.paths, "state_dir", None)
    if state_dir is None:
        return None
    candidate = Path(state_dir) / "grounded.db"
    return candidate if candidate.exists() else None


def _environment_db_path(settings: Any) -> Path | None:
    """Resolve the work DB path that owns persisted environment episodes."""
    db_path = getattr(settings.paths, "db_path", None)
    if db_path is None:
        return None
    candidate = resolve_db_path(db_path, StateDatabase.WORK)
    return candidate if candidate.exists() else None


def _runner() -> AutotuneRunner:
    settings = _ensure_initialized()
    return AutotuneRunner(
        repo_root=Path(__file__).resolve().parents[2],
        registry=LaneRegistry(),
        store=AutotuneStore(
            db_path=settings.paths.db_path,
            artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
        ),
    )


def _store() -> AutotuneStore:
    settings = _ensure_initialized()
    return AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )


def _experience_store() -> HarnessExperienceStore:
    settings = _ensure_initialized()
    return HarnessExperienceStore(settings.paths.state_dir / "artifacts" / "autotune")


def _session_manager() -> SessionManager:
    return SessionManager(store=_store(), registry=LaneRegistry())


def _idea_memory() -> IdeaMemory:
    return IdeaMemory(_store())


def _benchmark_manager() -> BenchmarkManager:
    return BenchmarkManager(_store())


def _review_root() -> Path:
    settings = _ensure_initialized()
    return settings.paths.state_dir / "artifacts" / "autotune" / "review"


def _refresh_review_artifacts() -> dict[str, str]:
    return build_review_artifacts(store=_store(), output_root=_review_root())
