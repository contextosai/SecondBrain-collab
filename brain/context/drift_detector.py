"""Context drift detector comparing changed source files against subsystem specs."""

from __future__ import annotations

import fnmatch
import subprocess
from pathlib import Path

from brain.state import EventLog

from .codified_context import CodifiedContextService
from .models import DriftReport, DriftSubsystem


class ContextDriftDetector:
    """Detect stale subsystem specs by diffing changed files against registry mappings."""

    def __init__(
        self,
        *,
        codified_context: CodifiedContextService,
        event_log: EventLog | None = None,
        workspace_root: Path | None = None,
    ):
        self.codified_context = codified_context
        self.event_log = event_log
        self.workspace_root = (workspace_root or Path.cwd()).resolve()

    def detect(self, base_ref: str, strict: bool = False) -> DriftReport:
        changed_files = self._changed_files(base_ref)
        stale: list[DriftSubsystem] = []

        for subsystem in self.codified_context.list_subsystems():
            changed_source = sorted(
                {
                    path
                    for path in changed_files
                    for pattern in subsystem.file_globs
                    if fnmatch.fnmatch(path, pattern)
                }
            )
            if not changed_source:
                continue

            changed_specs = sorted({path for path in changed_files if path in subsystem.spec_docs})
            if changed_specs:
                continue

            stale.append(
                DriftSubsystem(
                    subsystem_id=subsystem.id,
                    changed_source_files=changed_source,
                    spec_docs=list(subsystem.spec_docs),
                    changed_spec_docs=changed_specs,
                )
            )

        report = DriftReport(
            status="warning" if stale else "clean",
            base_ref=base_ref,
            changed_files=changed_files,
            stale_subsystems=stale,
            strict_blocked=bool(strict and stale),
        )
        self._log(report)
        return report

    def _changed_files(self, base_ref: str) -> list[str]:
        cmd = [
            "git",
            "-C",
            str(self.workspace_root),
            "diff",
            "--name-only",
            f"{base_ref}...HEAD",
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        except (subprocess.TimeoutExpired, OSError):
            return []
        if result.returncode != 0:
            return []
        files = [
            line.strip().replace("\\", "/") for line in result.stdout.splitlines() if line.strip()
        ]
        return sorted(dict.fromkeys(files))

    def _log(self, report: DriftReport) -> None:
        if self.event_log is None:
            return
        event_type = (
            "codified_context.drift_warning"
            if report.stale_subsystems
            else "codified_context.drift_clean"
        )
        self.event_log.log_event(
            event_type=event_type,
            actor="codified_context",
            inputs={"base_ref": report.base_ref},
            outputs={
                "status": report.status,
                "changed_file_count": len(report.changed_files),
                "stale_subsystems": [item.subsystem_id for item in report.stale_subsystems],
                "strict_blocked": report.strict_blocked,
            },
            status="failed" if report.strict_blocked else "completed",
        )
