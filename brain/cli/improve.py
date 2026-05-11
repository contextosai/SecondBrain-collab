"""Product-facing continuous improvement CLI."""

from __future__ import annotations

import json

import typer

from brain.cli._factory import console
from brain.improvement.service import ImprovementService


def register(app: typer.Typer) -> None:
    improve_app = typer.Typer(help="Continuously improve conversation quality from real failures.")
    conversations_app = typer.Typer(
        help="Intake, review, and validate continuous conversation improvements."
    )
    app.add_typer(improve_app, name="improve")
    improve_app.add_typer(conversations_app, name="conversations")

    @conversations_app.command("intake")
    def intake_command(
        recent_sessions: int = typer.Option(25, "--recent-sessions", min=1),
        recent_events: int = typer.Option(50, "--recent-events", min=1),
        synthetic_guard: list[str] = typer.Option([], "--synthetic-guard"),
        synthetic_pack: str = typer.Option("smoke", "--synthetic-pack"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a new conversation-improvement batch from recent failures and guards."""
        batch, cases, intake_path = ImprovementService().intake(
            recent_sessions=recent_sessions,
            recent_events=recent_events,
            synthetic_guards=synthetic_guard or None,
            synthetic_pack=synthetic_pack,
        )
        payload = {
            "batch_id": batch.batch_id,
            "status": batch.status,
            "case_count": len(cases),
            "intake_path": str(intake_path),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Created improvement batch:[/green] {batch.batch_id}")
        console.print(f"cases={len(cases)} intake={intake_path}")

    @conversations_app.command("review")
    def review_command(
        batch_id: str = typer.Argument(..., help="Improvement batch id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show prioritized cases and current decisions for one batch."""
        payload = ImprovementService().review(batch_id)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        counts = payload["counts"]
        console.print(
            f"batch={payload['batch']['batch_id']} total={counts['total_cases']} "
            f"auto={counts['auto_runnable']} manual={counts['manual_only']}"
        )
        for item in payload["items"][:20]:
            console.print(
                f"{item['improvement_case_id']} route={item['route']} "
                f"priority={item['priority_score']} auto={item['auto_runnable']} "
                f"decision={item['decision']} query={item['query']}"
            )

    @conversations_app.command("decide")
    def decide_command(
        batch_id: str = typer.Argument(..., help="Improvement batch id"),
        case_id: list[str] = typer.Option([], "--case", help="Improvement case id"),
        decision: str | None = typer.Option(None, "--decision", help="approved|deferred|rejected"),
        approve_all_runnable: bool = typer.Option(
            False,
            "--approve-all-runnable",
            help="Approve every auto-runnable non-guard case in the batch",
        ),
        notes: str | None = typer.Option(None, "--notes", help="Optional operator notes"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Record human decisions for one or more improvement cases."""
        if decision and decision not in {"approved", "deferred", "rejected"}:
            raise typer.BadParameter("--decision must be approved, deferred, or rejected")
        records = ImprovementService().decide(
            batch_id,
            case_ids=case_id or None,
            decision=decision,
            notes=notes,
            approve_all_runnable=approve_all_runnable,
        )
        payload = [record.model_dump(mode="json") for record in records]
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        for record in records:
            console.print(
                f"{record.improvement_case_id} -> {record.decision} by={record.decided_by}"
            )

    @conversations_app.command("run")
    def run_command(
        batch_id: str = typer.Argument(..., help="Improvement batch id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run approved improvements and validate them against replays and guards."""
        report = ImprovementService().run(batch_id)
        if json_out:
            typer.echo(report.model_dump_json(indent=2))
            return
        console.print(f"[green]Ran improvement batch:[/green] {report.batch_id}")
        for route_run in report.route_runs:
            console.print(
                f"{route_run.route}: status={route_run.status} "
                f"baseline={route_run.baseline_metric} candidate={route_run.candidate_metric} "
                f"guard_regressed={route_run.guard_regressed} replay_regressed={route_run.replay_regressed}"  # noqa: E501
            )
        console.print(f"report: {report.artifacts_dir}/run_report.json")

    @conversations_app.command("session")
    def session_command(
        session_id: str = typer.Argument(..., help="Chat session id"),
        provider: str | None = typer.Option(None, "--provider", help="Judge provider name"),
        attempts: int | None = typer.Option(
            None,
            "--attempts",
            min=1,
            help="Override the lane attempt cap",
        ),
        metric_threshold: float = typer.Option(
            90.0,
            "--metric-threshold",
            min=0.0,
            max=100.0,
            help="Deterministic score threshold on a 0-100 scale",
        ),
        judge_threshold: float = typer.Option(
            90.0,
            "--judge-threshold",
            min=0.0,
            max=100.0,
            help="LLM judge threshold on a 0-100 scale",
        ),
        synthetic_guard: list[str] = typer.Option(
            [],
            "--synthetic-guard",
            help="Synthetic guard suite to run alongside the selected session",
        ),
        synthetic_pack: str = typer.Option(
            "smoke",
            "--synthetic-pack",
            help="Synthetic guard pack",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run the session-scoped conversation improvement loop for one chat session."""
        report = ImprovementService().run_session(
            session_id,
            provider=provider,
            attempts=attempts,
            metric_threshold=metric_threshold,
            judge_threshold=judge_threshold,
            synthetic_guards=synthetic_guard or None,
            synthetic_pack=synthetic_pack,
        )
        if json_out:
            typer.echo(report.model_dump_json(indent=2))
            return
        summary = report.session_summary
        console.print(f"[green]Ran session improvement:[/green] {report.batch_id}")
        console.print(f"session={session_id} report={report.artifacts_dir}/run_report.json")
        if summary is not None:
            console.print(
                f"route={summary.route} thresholds_met={summary.thresholds_met} "
                f"baseline={summary.baseline_deterministic_score} best_iteration={summary.best_iteration}"  # noqa: E501
            )
            if summary.best_iteration is not None:
                best = next(
                    (
                        item
                        for item in summary.iterations
                        if item.iteration == summary.best_iteration
                    ),
                    None,
                )
                if best is not None:
                    console.print(
                        f"best deterministic={best.deterministic_score} "
                        f"judge={best.llm_judge_average} status={best.status}"
                    )
            if summary.remaining_risks:
                console.print(f"remaining_risks={'; '.join(summary.remaining_risks)}")

    @conversations_app.command("report")
    def report_command(
        batch_id: str | None = typer.Argument(None, help="Improvement batch id"),
        latest: bool = typer.Option(False, "--latest", help="Show the latest report"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show the latest improvement run report for one batch or globally."""
        report = ImprovementService().report(batch_id=batch_id, latest=latest)
        if json_out:
            typer.echo(report.model_dump_json(indent=2))
            return
        console.print(
            f"batch={report.batch_id} routes={len(report.route_runs)} cases={len(report.case_results)}"  # noqa: E501
        )
        for result in report.case_results:
            console.print(
                f"{result.improvement_case_id} route={result.route} outcome={result.outcome}"
            )
