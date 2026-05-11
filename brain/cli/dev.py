"""Developer-focused CLI workflows."""

from __future__ import annotations

import logging
from pathlib import Path

import typer
from rich.json import JSON
from rich.table import Table

from brain.dev import format_review_report, run_review

from ._factory import console, get_event_log

logger = logging.getLogger(__name__)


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
