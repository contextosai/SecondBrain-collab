"""Developer-focused CLI workflows."""

from __future__ import annotations

import json as _json
import logging
from pathlib import Path

import typer
from rich.json import JSON
from rich.table import Table

from brain.dev import (
    SILENT_FAILURES_BASELINE_PATH,
    TEST_QUALITY_BASELINE_PATH,
    format_review_report,
    load_silent_failure_baseline,
    load_test_quality_baseline,
    run_review,
    scan_silent_failures,
    scan_test_quality,
    silent_failure_counts,
    silent_failure_regressions,
    test_quality_counts,
    test_quality_regressions,
)

from ._factory import console, get_event_log

logger = logging.getLogger(__name__)

_SEVERITY_STYLE = {"high": "red", "medium": "yellow", "low": "cyan"}


def _resolve_scan_roots(scan: list[Path] | None, root: Path, default_subdir: str) -> list[Path]:
    """Resolve --scan / --root pair into existing absolute scan roots."""
    scan_roots = [p.resolve() for p in (scan or [root / default_subdir])]
    for path in scan_roots:
        if not path.exists():
            console.print(f"[red]scan root not found: {path}[/red]")
            raise typer.Exit(2)
    return scan_roots


def _render_scan_report(
    *,
    noun: str,
    findings: list,
    counts: dict[str, int],
    baseline: dict[str, int],
    regressions: dict[str, tuple[int, int]],
    min_severity: str,
    limit: int,
    baseline_path: Path,
    scan_roots: list[Path],
    json_out: bool,
    check_baseline: bool,
) -> None:
    """Shared renderer for scanner-style commands (silent-failures, test-quality).

    Raises ``typer.Exit(1)`` if there are regressions or if ``check_baseline``
    is off and any findings exist.
    """
    if json_out:
        payload = {
            "min_severity": min_severity,
            "scan_roots": [str(p) for p in scan_roots],
            "counts": counts,
            "baseline": baseline,
            "regressions": {
                rule: {"actual": actual, "baseline": base}
                for rule, (actual, base) in regressions.items()
            },
            "findings": [f.to_dict() for f in findings],
        }
        typer.echo(_json.dumps(payload, indent=2))
        if regressions or (not check_baseline and findings):
            raise typer.Exit(1)
        return

    if not findings:
        console.print(f"[green]ok:[/green] no {noun} findings")
    else:
        summary = ", ".join(f"{rid}={n}" for rid, n in sorted(counts.items()))
        console.print(f"[bold]{noun.capitalize()} findings:[/bold] {len(findings)} ({summary})")
        table = Table(title=f"Findings (severity >= {min_severity})")
        table.add_column("Sev", style="white")
        table.add_column("Rule", style="cyan")
        table.add_column("Location", style="white")
        table.add_column("Snippet", style="dim")
        for f in findings[:limit]:
            style = _SEVERITY_STYLE.get(f.severity, "white")
            table.add_row(
                f"[{style}]{f.severity}[/{style}]",
                f.rule_id,
                f"{f.file}:{f.line}",
                f.snippet,
            )
        console.print(table)
        if len(findings) > limit:
            console.print(
                f"[dim]... {len(findings) - limit} more hidden; use --limit N or --json.[/dim]"
            )

    if check_baseline and baseline:
        if regressions:
            console.print("[red]Regressions vs baseline:[/red]")
            for rule, (actual, base) in sorted(regressions.items()):
                console.print(f"  {rule}: [red]{actual}[/red] > baseline {base}")
            console.print(
                f"[dim]Baseline: {baseline_path.name} — "
                "fix offending sites or lower the entry once cleaned.[/dim]"
            )
            raise typer.Exit(1)
        else:
            console.print(f"[green]No regressions[/green] (baseline {_json.dumps(baseline)})")

    if regressions or (not check_baseline and findings):
        raise typer.Exit(1)


def register(dev_app: typer.Typer) -> None:
    @dev_app.command("review")
    def review_cmd(
        timeout_s: int = typer.Option(240, "--timeout-s", help="Per-step timeout seconds"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run formatting, lint, type checks, and tests with prioritized findings."""
        report = run_review(cwd=Path.cwd(), timeout_s=timeout_s)

        try:
            event_log = get_event_log()
            event_log.log_action(
                action_type="dev_review",
                description="Developer review workflow",
                input_data={"cwd": str(Path.cwd()), "timeout_s": timeout_s},
                output_data={
                    "ok": report.ok,
                    "steps": [
                        {
                            "step_id": step.step_id,
                            "status": step.status,
                            "exit_code": step.exit_code,
                            "duration_ms": step.duration_ms,
                        }
                        for step in report.steps
                    ],
                    "findings": [
                        {
                            "priority": finding.priority,
                            "step_id": finding.step_id,
                            "title": finding.title,
                        }
                        for finding in report.findings
                    ],
                },
                status="completed" if report.ok else "failed",
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Skipping dev review event log write: %s", exc)

        if json_out:
            console.print(JSON.from_data(report.to_dict()))
            if not report.ok:
                raise typer.Exit(1)
            return

        table = Table(title="Review Steps")
        table.add_column("Step", style="cyan")
        table.add_column("Status", style="magenta")
        table.add_column("Duration (ms)", style="white", justify="right")
        table.add_column("Command", style="green")
        for step in report.steps:
            table.add_row(
                step.step_id,
                step.status,
                str(step.duration_ms),
                " ".join(step.command),
            )
        console.print(table)
        console.print(format_review_report(report), markup=False)
        if not report.ok:
            raise typer.Exit(1)

    @dev_app.command("silent-failures")
    def silent_failures_cmd(
        scan: list[Path] = typer.Option(
            None,
            "--scan",
            help="Source root to scan (repeatable). Default: brain/ under the repo root.",
        ),
        root: Path = typer.Option(
            Path.cwd(),
            "--root",
            help="Repo root used for relative-path reporting.",
        ),
        min_severity: str = typer.Option(
            "high",
            "--min-severity",
            help="Only report findings at or above this severity (low|medium|high).",
        ),
        limit: int = typer.Option(
            20,
            "--limit",
            help="Max findings to render in the table (use --json for full output).",
        ),
        check_baseline: bool = typer.Option(
            True,
            "--check-baseline/--no-check-baseline",
            help="After scanning, compare counts against tools/silent_failures_baseline.json.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Surface swallowed-exception / no-log handlers (see brain/dev/silent_failures.py)."""
        if min_severity not in {"low", "medium", "high"}:
            console.print("[red]--min-severity must be one of: low, medium, high[/red]")
            raise typer.Exit(2)

        scan_roots = _resolve_scan_roots(scan, root, "brain")
        findings = scan_silent_failures(
            repo_root=root.resolve(),
            scan_roots=scan_roots,
            min_severity=min_severity,
        )
        counts = silent_failure_counts(findings)

        baseline: dict[str, int] = {}
        regressions: dict[str, tuple[int, int]] = {}
        if check_baseline:
            try:
                baseline = load_silent_failure_baseline(SILENT_FAILURES_BASELINE_PATH)
            except (OSError, ValueError) as exc:
                logger.warning("Could not read silent-failure baseline: %s", exc)
                baseline = {}
            else:
                regressions = silent_failure_regressions(findings, baseline)

        _render_scan_report(
            noun="silent-failure",
            findings=findings,
            counts=counts,
            baseline=baseline,
            regressions=regressions,
            min_severity=min_severity,
            limit=limit,
            baseline_path=SILENT_FAILURES_BASELINE_PATH,
            scan_roots=scan_roots,
            json_out=json_out,
            check_baseline=check_baseline,
        )

    @dev_app.command("test-quality")
    def test_quality_cmd(
        scan: list[Path] = typer.Option(
            None,
            "--scan",
            help="Test root to scan (repeatable). Default: tests/ under the repo root.",
        ),
        root: Path = typer.Option(
            Path.cwd(),
            "--root",
            help="Repo root used for relative-path reporting.",
        ),
        min_severity: str = typer.Option(
            "high",
            "--min-severity",
            help="Only report findings at or above this severity (low|medium|high).",
        ),
        limit: int = typer.Option(
            20,
            "--limit",
            help="Max findings to render in the table (use --json for full output).",
        ),
        check_baseline: bool = typer.Option(
            True,
            "--check-baseline/--no-check-baseline",
            help="After scanning, compare counts against tools/test_quality_baseline.json.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Surface empty / no-assertion / unexplained-skip tests (see brain/dev/test_quality.py)."""
        if min_severity not in {"low", "medium", "high"}:
            console.print("[red]--min-severity must be one of: low, medium, high[/red]")
            raise typer.Exit(2)

        scan_roots = _resolve_scan_roots(scan, root, "tests")
        findings = scan_test_quality(
            repo_root=root.resolve(),
            scan_roots=scan_roots,
            min_severity=min_severity,
        )
        counts = test_quality_counts(findings)

        baseline: dict[str, int] = {}
        regressions: dict[str, tuple[int, int]] = {}
        if check_baseline:
            try:
                baseline = load_test_quality_baseline(TEST_QUALITY_BASELINE_PATH)
            except (OSError, ValueError) as exc:
                logger.warning("Could not read test-quality baseline: %s", exc)
                baseline = {}
            else:
                regressions = test_quality_regressions(findings, baseline)

        _render_scan_report(
            noun="test-quality",
            findings=findings,
            counts=counts,
            baseline=baseline,
            regressions=regressions,
            min_severity=min_severity,
            limit=limit,
            baseline_path=TEST_QUALITY_BASELINE_PATH,
            scan_roots=scan_roots,
            json_out=json_out,
            check_baseline=check_baseline,
        )
