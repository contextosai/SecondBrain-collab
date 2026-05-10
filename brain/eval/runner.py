"""Evaluation harness runner."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class EvalResult:
    ok: bool
    returncode: int
    output: str
    report_path: Path


class EvalRunner:
    """Run regression checks and write markdown report."""

    def __init__(self, repo_root: Path, reports_dir: Path):
        self.repo_root = Path(repo_root)
        self.reports_dir = Path(reports_dir)
        self.reports_dir.mkdir(parents=True, exist_ok=True)

    def run(self) -> EvalResult:
        cmd = ["pytest", "-q"]
        proc = subprocess.run(cmd, cwd=self.repo_root, capture_output=True, text=True)
        output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = self.reports_dir / f"eval_{ts}.md"
        report_path.write_text(
            "\n".join(
                [
                    f"# Eval Report ({ts})",
                    "",
                    f"- Command: `{' '.join(cmd)}`",
                    f"- Return code: `{proc.returncode}`",
                    f"- Status: `{'PASS' if proc.returncode == 0 else 'FAIL'}`",
                    "",
                    "## Output",
                    "```text",
                    output.strip(),
                    "```",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return EvalResult(
            ok=proc.returncode == 0,
            returncode=proc.returncode,
            output=output,
            report_path=report_path,
        )
