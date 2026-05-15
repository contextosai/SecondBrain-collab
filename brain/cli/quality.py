"""Unified quality control plane CLI."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.json import JSON
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console, get_event_log, get_trace_store
from brain.quality import REVIEW_ROLES, HarnessQualityService, QualityService


def _service() -> QualityService:
    settings = _ensure_initialized()
    return QualityService.from_settings(
        settings=settings,
        event_log=get_event_log(),
        trace_store=get_trace_store(),
    )


def _harness_service() -> HarnessQualityService:
    settings = _ensure_initialized()
    return HarnessQualityService.from_settings(settings=settings, quality_service=_service())


def _print_harness_report(payload: dict) -> None:
    summary = payload.get("summary", {})
    console.print(
        f"[bold]Harness Audit[/bold] gate={summary.get('gate', 'ALLOW')} "
        f"findings={summary.get('finding_count', 0)} "
        f"docs_hygiene={summary.get('docs_hygiene_count', 0)} "
        f"coverage_gaps={summary.get('coverage_gap_count', 0)} "
        f"replay_gaps={summary.get('missing_replay_eval_coverage_count', 0)}"
    )
    findings = payload.get("findings") or []
    if not findings:
        console.print("[dim]No harness findings.[/dim]")
        return
    table = Table(title="Harness Findings")
    table.add_column("Severity", style="magenta")
    table.add_column("Role", style="cyan")
    table.add_column("Surface", style="white")
    table.add_column("Title", style="white")
    table.add_column("Fix Hint", style="dim")
    for item in findings[:12]:
        table.add_row(
            str(item.get("severity", "")),
            str(item.get("role", "")),
            str(item.get("surface", "")),
            str(item.get("title", "")),
            str(item.get("fix_hint", "")),
        )
    console.print(table)
    if len(findings) > 12:
        console.print(f"[dim]... {len(findings) - 12} more findings hidden; use --json.[/dim]")


def _print_gc_report(payload: dict) -> None:
    proposals = payload.get("proposals") or []
    console.print(
        f"[bold]Harness GC[/bold] proposals={len(proposals)} lookback={payload.get('lookback')}"
    )
    if not proposals:
        console.print("[dim]No harness GC proposals.[/dim]")
        return
    table = Table(title="Harness GC Proposals")
    table.add_column("Kind", style="cyan")
    table.add_column("Priority", justify="right")
    table.add_column("Title", style="white")
    table.add_column("Target", style="dim")
    for item in proposals[:12]:
        table.add_row(
            str(item.get("kind", "")),
            f"{float(item.get('priority', 0.0) or 0.0):.2f}",
            str(item.get("title", "")),
            str(item.get("target", "")),
        )
    console.print(table)
    if len(proposals) > 12:
        console.print(f"[dim]... {len(proposals) - 12} more proposals hidden; use --json.[/dim]")


def _matcher_list(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _print_pipeline_payload(title: str, payload: dict) -> None:
    run = payload.get("run") or {}
    stats = payload.get("stats") or run.get("stats") or {}
    console.print(
        f"[bold]{title}[/bold] run={run.get('run_id', '')} "
        f"status={run.get('status', '')} stage={run.get('stage', '')}"
    )
    if stats:
        console.print(JSON.from_data(stats))


def _print_pipeline_status(payload: dict) -> None:
    records = payload.get("records") or {}
    findings = payload.get("findings") or {}
    console.print(
        f"[bold]Harness Pipeline[/bold] tracked={records.get('tracked', 0)} "
        f"findings={findings.get('total', 0)}"
    )
    table = Table(title="Harness Pipeline Counts")
    table.add_column("Group", style="cyan")
    table.add_column("Value", style="white")
    table.add_column("Count", justify="right")
    for group, mapping in (
        ("records", records.get("by_status") or {}),
        ("severity", findings.get("by_severity") or {}),
        ("gate", findings.get("by_gate") or {}),
        ("revalidation", payload.get("revalidation") or {}),
    ):
        for key, value in dict(mapping).items():
            table.add_row(group, str(key), str(value))
    console.print(table)


def register(app: typer.Typer) -> None:
    quality_app = typer.Typer(help="Unified quality control plane for runs, suites, and gates.")
    app.add_typer(quality_app, name="quality")
    harness_app = typer.Typer(help="Offline operating-harness audits, reviews, and GC proposals.")
    quality_app.add_typer(harness_app, name="harness")

    @harness_app.command("audit")
    def quality_harness_audit(
        max_file_lines: int = typer.Option(
            600,
            "--max-file-lines",
            min=50,
            max=5000,
            help="Line threshold for agent-hostile files.",
        ),
        changed_only: bool = typer.Option(
            False,
            "--changed-only",
            help="Only scan files currently changed in git status.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Audit the local operating harness for agent-readiness gaps."""
        report = _harness_service().audit(
            max_file_lines=max_file_lines,
            changed_only=changed_only,
        )
        payload = report.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_harness_report(payload)

    @harness_app.command("review")
    def quality_harness_review(
        role: str = typer.Option(..., "--role", help=f"Review role: {', '.join(REVIEW_ROLES)}"),
        changed_only: bool = typer.Option(
            False,
            "--changed-only",
            help="Only review files currently changed in git status.",
        ),
        max_file_lines: int = typer.Option(
            600,
            "--max-file-lines",
            min=50,
            max=5000,
            help="Line threshold for runtime-contract reviews.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run one deterministic harness review role."""
        normalized_role = role.strip()
        if normalized_role not in REVIEW_ROLES:
            console.print(
                f"[red]Unknown harness review role:[/red] {role}\n"
                f"[dim]Known roles: {', '.join(REVIEW_ROLES)}[/dim]"
            )
            raise typer.Exit(1)
        report = _harness_service().review(
            role=normalized_role,  # type: ignore[arg-type]
            changed_only=changed_only,
            max_file_lines=max_file_lines,
        )
        payload = report.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_harness_report(payload)

    @harness_app.command("gc")
    def quality_harness_gc(
        last: str = typer.Option("7d", "--last", help="Lookback label for the GC report."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Propose harness improvements from recent failures and repeated review pressure."""
        report = _harness_service().gc(last=last)
        payload = report.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_gc_report(payload)

    @harness_app.command("scan")
    def quality_harness_scan(
        changed_only: bool = typer.Option(
            False,
            "--changed-only",
            help="Only scan files currently changed in git status.",
        ),
        matchers: str = typer.Option(
            "",
            "--matchers",
            help="Comma-separated matcher ids to run.",
        ),
        limit: int | None = typer.Option(None, "--limit", min=1, help="Maximum files to scan."),
        path_filter: str = typer.Option("", "--filter", help="Only include paths containing text."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Scan source files into persisted harness candidates."""
        payload = _harness_service().scan_pipeline(
            changed_only=changed_only,
            matcher_ids=_matcher_list(matchers),
            limit=limit,
            path_filter=path_filter,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_pipeline_payload("Harness Scan", payload)

    @harness_app.command("process")
    def quality_harness_process(
        run_id: str = typer.Option("", "--run-id", help="Source scan run id label."),
        changed_only: bool = typer.Option(
            False,
            "--changed-only",
            help="Only process records for files currently changed in git status.",
        ),
        matchers: str = typer.Option(
            "",
            "--matchers",
            help="Comma-separated matcher ids to process.",
        ),
        limit: int | None = typer.Option(
            None, "--limit", min=1, help="Maximum records to process."
        ),
        path_filter: str = typer.Option("", "--filter", help="Only include paths containing text."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Process persisted harness candidates into findings."""
        payload = _harness_service().process_pipeline(
            run_id=run_id or None,
            changed_only=changed_only,
            matcher_ids=_matcher_list(matchers),
            limit=limit,
            path_filter=path_filter,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_pipeline_payload("Harness Process", payload)

    @harness_app.command("revalidate")
    def quality_harness_revalidate(
        force: bool = typer.Option(False, "--force", help="Recompute existing verdicts."),
        matchers: str = typer.Option(
            "",
            "--matchers",
            help="Comma-separated matcher ids to revalidate.",
        ),
        limit: int | None = typer.Option(
            None,
            "--limit",
            min=1,
            help="Maximum records to revalidate.",
        ),
        path_filter: str = typer.Option("", "--filter", help="Only include paths containing text."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Revalidate persisted harness findings against current source."""
        payload = _harness_service().revalidate_pipeline(
            force=force,
            matcher_ids=_matcher_list(matchers),
            limit=limit,
            path_filter=path_filter,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_pipeline_payload("Harness Revalidate", payload)

    @harness_app.command("enrich")
    def quality_harness_enrich(
        limit: int | None = typer.Option(None, "--limit", min=1, help="Maximum records to enrich."),
        path_filter: str = typer.Option("", "--filter", help="Only include paths containing text."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Enrich persisted harness records with local git context."""
        payload = _harness_service().enrich_pipeline(limit=limit, path_filter=path_filter)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_pipeline_payload("Harness Enrich", payload)

    @harness_app.command("status")
    def quality_harness_status(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show persisted harness pipeline status."""
        payload = _harness_service().status_pipeline()
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_pipeline_status(payload)

    @harness_app.command("export")
    def quality_harness_export(
        format_: str = typer.Option(
            "json",
            "--format",
            help="Export format: json or md-dir.",
        ),
        output: Path | None = typer.Option(
            None,
            "--output",
            help="Directory for --format md-dir output.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Export persisted harness records as JSON or per-finding Markdown."""
        payload = _harness_service().export_pipeline(fmt=format_, output_dir=output)
        if json_out or format_ == "json":
            typer.echo(json.dumps(payload, indent=2))
            return
        _print_pipeline_payload("Harness Export", payload)

    @quality_app.command("summary")
    def quality_summary(
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Runs to aggregate"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the aggregated control-plane summary."""
        payload = _service().summary(run_limit=limit)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        cards = payload["cards"]
        gate = payload["latest_gate"]
        console.print(
            f"[bold]Quality Summary[/bold]\n"
            f"gate={cards['gate']} overall_score={cards['overall_score']:.2f} "
            f"failure_rate={cards['failure_rate']:.1%} blocked_rate={cards['blocked_rate']:.1%} "
            f"p95_latency_ms={cards['p95_latency_ms']}"
        )
        console.print(f"[dim]{'; '.join(gate.get('reasons', []))}[/dim]")
        issues = payload.get("improvement_issues") or []
        if issues:
            table = Table(title="Improvement Issues")
            table.add_column("Issue", style="cyan")
            table.add_column("Severity", style="magenta")
            table.add_column("Status", style="yellow")
            table.add_column("Count", justify="right")
            table.add_column("Title", style="white")
            for item in issues[:8]:
                table.add_row(
                    str(item.get("issue_id", "")),
                    str(item.get("severity", "")),
                    str(item.get("status", "")),
                    str(item.get("recurrence_count", "")),
                    str(item.get("title", "")),
                )
            console.print(table)
        regressions = payload["top_regressions"]
        if regressions:
            table = Table(title="Top Regressions")
            table.add_column("Kind", style="cyan")
            table.add_column("Title", style="white")
            table.add_column("Status", style="magenta")
            table.add_column("Count", justify="right")
            table.add_column("Score", justify="right")
            for item in regressions[:8]:
                table.add_row(
                    str(item.get("kind", "")),
                    str(item.get("title", "")),
                    str(item.get("status", "")),
                    str(item.get("occurrences", 1)),
                    str(item.get("score", "")),
                )
            console.print(table)
        replay = payload.get("replay_backlog") or []
        if replay:
            table = Table(title="Replay Backlog")
            table.add_column("Case", style="cyan")
            table.add_column("Suite", style="white")
            table.add_column("Priority", justify="right")
            table.add_column("Signatures", style="magenta")
            for item in replay[:8]:
                table.add_row(
                    str(item.get("case_id", "")),
                    str(item.get("target_suite", "")),
                    str(item.get("priority", "")),
                    ", ".join(str(v) for v in item.get("failure_signatures", [])[:3]),
                )
            console.print(table)

    @quality_app.command("improvement-issues")
    def quality_improvement_issues(
        status: str = typer.Option("", "--status", help="Filter by issue status"),
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Issues to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List recurring failure clusters that need gated improvement work."""
        rows = _service().list_improvement_issues(status=status or None, limit=limit)
        if json_out:
            typer.echo(json.dumps({"improvement_issues": rows}, indent=2))
            return
        table = Table(title="Quality Improvement Issues")
        table.add_column("Issue", style="cyan")
        table.add_column("Severity", style="magenta")
        table.add_column("Status", style="yellow")
        table.add_column("Count", justify="right")
        table.add_column("Gate", style="white")
        table.add_column("Title", style="white")
        for row in rows:
            table.add_row(
                str(row.get("issue_id", "")),
                str(row.get("severity", "")),
                str(row.get("status", "")),
                str(row.get("recurrence_count", "")),
                str(row.get("gate_status", "")),
                str(row.get("title", "")),
            )
        console.print(table)

    @quality_app.command("runs")
    def quality_runs(
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Runs to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List quality runs and suite artifacts."""
        rows = _service().list_runs(limit=limit)
        if json_out:
            typer.echo(json.dumps({"runs": rows}, indent=2))
            return
        table = Table(title="Quality Runs")
        table.add_column("Quality ID", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Status", style="magenta")
        table.add_column("Gate", style="yellow")
        table.add_column("Score", justify="right")
        for row in rows:
            table.add_row(
                str(row.get("quality_run_id", "")),
                str(row.get("title", "")),
                str(row.get("status", "")),
                str(row.get("gate", "")),
                f"{float(row.get('overall_score', 0.0) or 0.0):.2f}",
            )
        console.print(table)

    @quality_app.command("show")
    def quality_show(
        quality_run_id: str = typer.Argument(..., help="Quality run identifier"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one quality run, trace, or suite artifact."""
        payload = _service().get_run(quality_run_id)
        if payload is None:
            console.print(f"[red]Quality run not found:[/red] {quality_run_id}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON.from_data(payload))

    @quality_app.command("suites")
    def quality_suites(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List suite health across deterministic, judged, and scenario evals."""
        rows = _service().list_suites()
        if json_out:
            typer.echo(json.dumps({"suites": rows}, indent=2))
            return
        table = Table(title="Quality Suites")
        table.add_column("Suite", style="cyan")
        table.add_column("Family", style="white")
        table.add_column("Status", style="magenta")
        table.add_column("Total", justify="right")
        table.add_column("Avg", justify="right")
        for row in rows:
            table.add_row(
                str(row.get("suite_name", "")),
                str(row.get("family", "")),
                str(row.get("status", "")),
                str(row.get("total", "")),
                f"{float(row.get('avg_score', 0.0) or 0.0):.2f}",
            )
        console.print(table)

    @quality_app.command("replay-cases")
    def quality_replay_cases(
        status: str = typer.Option("", "--status", help="Filter by replay case status"),
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Cases to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List proposed and promoted private replay cases."""
        rows = _service().list_replay_cases(status=status or None, limit=limit)
        if json_out:
            typer.echo(json.dumps({"replay_cases": rows}, indent=2))
            return
        table = Table(title="Quality Replay Cases")
        table.add_column("Case", style="cyan")
        table.add_column("Status", style="magenta")
        table.add_column("Suite", style="white")
        table.add_column("Priority", justify="right")
        table.add_column("Source", style="dim")
        for row in rows:
            table.add_row(
                str(row.get("case_id", "")),
                str(row.get("status", "")),
                str(row.get("target_suite", "")),
                str(row.get("priority", "")),
                str(row.get("source_quality_run_id", "")),
            )
        console.print(table)

    @quality_app.command("promote-replay")
    def quality_promote_replay(
        case_id: str = typer.Argument(..., help="Replay case id to promote"),
        notes: str = typer.Option("", "--notes", help="Operator note for the promotion"),
        force: bool = typer.Option(False, "--force", help="Promote again if already promoted"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Promote a proposed replay case into an internal replay eval suite."""
        payload = _service().promote_replay_case(case_id, notes=notes, force=force)
        if payload is None:
            console.print(f"[red]Replay case not found:[/red] {case_id}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        benchmark_candidate = payload.get("benchmark_candidate_id")
        benchmark_note = (
            f" benchmark_candidate={benchmark_candidate}" if benchmark_candidate else ""
        )
        console.print(
            f"[bold]Promoted replay case[/bold] case={case_id} "
            f"suite={payload.get('target_suite')} eval_run={payload.get('eval_run_id')}"
            f"{benchmark_note}"
        )

    @quality_app.command("run-replay")
    def quality_run_replay(
        case_id: str = typer.Argument(..., help="Replay case id to execute"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Execute a replay case and persist measured pass/fail evidence."""
        payload = _service().run_replay_case(case_id)
        if payload is None:
            console.print(f"[red]Replay case not found:[/red] {case_id}")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        result = payload.get("result") or {}
        console.print(
            f"[bold]Replay executed[/bold] case={case_id} "
            f"status={payload.get('status')} adapter={result.get('adapter')} "
            f"eval_run={payload.get('eval_run_id')}"
        )
        if result.get("reason"):
            console.print(f"- {result.get('reason')}")

    @quality_app.command("replay-results")
    def quality_replay_results(
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Results to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List measured replay executions linked into quality evidence."""
        links = [
            row
            for row in _service().list_replay_evidence_links(limit=limit)
            if str(row.get("link_id") or "").startswith("qrel_replay_result:")
        ]
        if json_out:
            typer.echo(json.dumps({"replay_results": links}, indent=2))
            return
        table = Table(title="Quality Replay Results")
        table.add_column("Case", style="cyan")
        table.add_column("State", style="magenta")
        table.add_column("Eval Run", style="white")
        table.add_column("Adapter", style="dim")
        for row in links:
            metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            result = metadata.get("latest_replay_result") if isinstance(metadata, dict) else {}
            if not isinstance(result, dict):
                result = {}
            table.add_row(
                str(row.get("replay_case_id", "")),
                str(row.get("promotion_state", "")),
                str(row.get("eval_run_id", "")),
                str(result.get("adapter", "")),
            )
        console.print(table)

    @quality_app.command("replay-create")
    def quality_replay_create(
        quality_run_id: str = typer.Option("", "--quality-run-id", help="Source quality run id"),
        trace_id: str = typer.Option("", "--trace-id", help="Source trace id"),
        session_id: str = typer.Option("", "--session-id", help="Source session id"),
        notes: str = typer.Option("", "--notes", help="Operator note for the replay case"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a replay case from a quality run, trace, or session."""
        selected = sum(1 for value in (quality_run_id, trace_id, session_id) if value.strip())
        if selected != 1:
            console.print(
                "[red]Provide exactly one of --quality-run-id, --trace-id, or --session-id.[/red]"
            )
            raise typer.Exit(1)
        payload = _service().create_replay_case(
            quality_run_id=quality_run_id or None,
            trace_id=trace_id or None,
            session_id=session_id or None,
            notes=notes,
        )
        if payload is None:
            console.print("[red]No matching quality run found for replay creation.[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        replay_case = payload.get("replay_case") or {}
        console.print(
            f"[bold]Created replay case[/bold] case={replay_case.get('case_id')} "
            f"suite={replay_case.get('target_suite')}"
        )

    @quality_app.command("gate")
    def quality_gate(
        surface: str = typer.Option("all", "--surface", help="Relevant surface to evaluate"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the latest composite gate decision."""
        payload = _service().latest_gate(relevant_surface=surface)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]Quality Gate[/bold] surface={payload['relevant_surface']} gate={payload['gate']}"  # noqa: E501
        )
        for reason in payload.get("reasons", []):
            console.print(f"- {reason}")
