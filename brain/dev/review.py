"""Deterministic local review workflow (format/lint/typecheck/tests)."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ReviewStep:
    id: str
    title: str
    command: tuple[str, ...]
    priority_on_fail: int
    available: bool
    skip_reason: str | None = None


@dataclass(frozen=True)
class ReviewStepResult:
    step_id: str
    title: str
    status: str  # passed | failed | skipped | error
    command: tuple[str, ...]
    exit_code: int | None
    duration_ms: int
    stdout: str
    stderr: str
    skip_reason: str | None = None


@dataclass(frozen=True)
class ReviewFinding:
    priority: int
    step_id: str
    title: str
    detail: str


@dataclass(frozen=True)
class ReviewReport:
    project_root: Path
    steps: tuple[ReviewStepResult, ...]
    findings: tuple[ReviewFinding, ...]

    @property
    def ok(self) -> bool:
        return not any(step.status in {"failed", "error"} for step in self.steps)

    def to_dict(self) -> dict[str, object]:
        return {
            "project_root": str(self.project_root),
            "ok": self.ok,
            "steps": [
                {
                    "step_id": step.step_id,
                    "title": step.title,
                    "status": step.status,
                    "command": list(step.command),
                    "exit_code": step.exit_code,
                    "duration_ms": step.duration_ms,
                    "skip_reason": step.skip_reason,
                    "stdout": step.stdout,
                    "stderr": step.stderr,
                }
                for step in self.steps
            ],
            "findings": [
                {
                    "priority": finding.priority,
                    "step_id": finding.step_id,
                    "title": finding.title,
                    "detail": finding.detail,
                }
                for finding in self.findings
            ],
        }


def discover_review_steps(cwd: Path) -> tuple[ReviewStep, ...]:
    """Discover review checks supported by current project/toolchain."""
    root = find_project_root(cwd)
    pyproject = _load_pyproject(root)
    has_mypy_config = _has_mypy_config(root, pyproject)
    has_ruff = _module_available("ruff")
    has_pytest = _module_available("pytest")
    has_mypy = _module_available("mypy") and has_mypy_config

    return (
        _step(
            "format",
            "Format check",
            (sys.executable, "-m", "ruff", "format", "--check", "."),
            3,
            available=has_ruff,
            skip_reason=None if has_ruff else "ruff not installed in current Python environment",
        ),
        _step(
            "lint",
            "Lint",
            (sys.executable, "-m", "ruff", "check", "."),
            2,
            available=has_ruff,
            skip_reason=None if has_ruff else "ruff not installed in current Python environment",
        ),
        _step(
            "typecheck",
            "Type check",
            (sys.executable, "-m", "mypy", "."),
            2,
            available=has_mypy,
            skip_reason=None if has_mypy else "mypy not configured or unavailable",
        ),
        _step(
            "tests",
            "Tests",
            (sys.executable, "-m", "pytest", "-q"),
            1,
            available=has_pytest,
            skip_reason=None
            if has_pytest
            else "pytest not installed in current Python environment",
        ),
    )


def run_review(
    *,
    cwd: Path | None = None,
    timeout_s: int = 240,
) -> ReviewReport:
    """Run review checks in deterministic order and return a prioritized report."""
    project_root = find_project_root(cwd or Path.cwd())
    steps = discover_review_steps(project_root)
    step_results: list[ReviewStepResult] = []
    findings: list[ReviewFinding] = []

    with tempfile.TemporaryDirectory(prefix="secondbrain-review-") as review_tmp:
        review_env = _review_subprocess_env(Path(review_tmp))

        for step in steps:
            if not step.available:
                step_results.append(
                    ReviewStepResult(
                        step_id=step.id,
                        title=step.title,
                        status="skipped",
                        command=step.command,
                        exit_code=None,
                        duration_ms=0,
                        stdout="",
                        stderr="",
                        skip_reason=step.skip_reason,
                    )
                )
                continue

            started = time.perf_counter()
            try:
                completed = subprocess.run(
                    list(step.command),
                    cwd=project_root,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    env=review_env,
                )
                duration_ms = int((time.perf_counter() - started) * 1000)
                status = "passed" if completed.returncode == 0 else "failed"
                step_result = ReviewStepResult(
                    step_id=step.id,
                    title=step.title,
                    status=status,
                    command=step.command,
                    exit_code=completed.returncode,
                    duration_ms=duration_ms,
                    stdout=(completed.stdout or "").strip(),
                    stderr=(completed.stderr or "").strip(),
                )
                step_results.append(step_result)
                if status != "passed":
                    findings.append(
                        ReviewFinding(
                            priority=step.priority_on_fail,
                            step_id=step.id,
                            title=f"[P{step.priority_on_fail}] {step.title} failed",
                            detail=_failure_detail(step_result),
                        )
                    )
            except subprocess.TimeoutExpired as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                step_result = ReviewStepResult(
                    step_id=step.id,
                    title=step.title,
                    status="error",
                    command=step.command,
                    exit_code=None,
                    duration_ms=duration_ms,
                    stdout=(exc.stdout or "").strip() if isinstance(exc.stdout, str) else "",
                    stderr=(exc.stderr or "").strip() if isinstance(exc.stderr, str) else "",
                )
                step_results.append(step_result)
                findings.append(
                    ReviewFinding(
                        priority=1,
                        step_id=step.id,
                        title="[P1] Review step timed out",
                        detail=f"{step.title} exceeded timeout ({timeout_s}s).",
                    )
                )

    ordered_findings = tuple(sorted(findings, key=lambda item: (item.priority, item.step_id)))
    return ReviewReport(
        project_root=project_root,
        steps=tuple(step_results),
        findings=ordered_findings,
    )


def format_review_report(report: ReviewReport) -> str:
    """Render compact, readable text report."""
    lines: list[str] = []
    lines.append(f"Review root: {report.project_root}")
    lines.append("Checks:")
    for step in report.steps:
        marker = {
            "passed": "PASS",
            "failed": "FAIL",
            "skipped": "SKIP",
            "error": "ERR ",
        }.get(step.status, "UNKN")
        cmd = " ".join(step.command)
        if step.status == "skipped" and step.skip_reason:
            lines.append(f"- {marker} {step.step_id}: {cmd} ({step.skip_reason})")
        else:
            lines.append(f"- {marker} {step.step_id}: {cmd} ({step.duration_ms} ms)")

    if report.findings:
        lines.append("Findings:")
        for finding in report.findings:
            lines.append(f"- {finding.title} ({finding.step_id}): {finding.detail}")
    else:
        lines.append("Findings: none")
    return "\n".join(lines)


def find_project_root(start: Path) -> Path:
    resolved = start.resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / "pyproject.toml").is_file() or (candidate / ".git").exists():
            return candidate
    return resolved


def _step(
    step_id: str,
    title: str,
    command: tuple[str, ...],
    priority_on_fail: int,
    *,
    available: bool | None = None,
    skip_reason: str | None = None,
) -> ReviewStep:
    if available is None:
        available = shutil.which(command[0]) is not None
        if not available and skip_reason is None:
            skip_reason = f"{command[0]} not installed"
    return ReviewStep(
        id=step_id,
        title=title,
        command=command,
        priority_on_fail=priority_on_fail,
        available=available,
        skip_reason=skip_reason if not available else None,
    )


def _load_pyproject(project_root: Path) -> dict[str, object]:
    pyproject_path = project_root / "pyproject.toml"
    if not pyproject_path.is_file():
        return {}
    try:
        with pyproject_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _module_available(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def _review_subprocess_env(review_tmp: Path) -> dict[str, str]:
    state_dir = review_tmp / "state"
    vault_dir = review_tmp / "vault"
    state_dir.mkdir(parents=True, exist_ok=True)
    vault_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("SB_STATE_DIR", str(state_dir))
    env.setdefault("SB_VAULT_DIR", str(vault_dir))
    env["SB_REVIEW_STATE_BASE"] = str(review_tmp / "xdist")
    return env


def _has_mypy_config(project_root: Path, pyproject: dict[str, object]) -> bool:
    tool = pyproject.get("tool")
    if isinstance(tool, dict) and isinstance(tool.get("mypy"), dict):
        return True
    for file_name in ("mypy.ini", ".mypy.ini"):
        if (project_root / file_name).is_file():
            return True
    setup_cfg = project_root / "setup.cfg"
    if setup_cfg.is_file():
        try:
            content = setup_cfg.read_text(encoding="utf-8")
        except OSError:
            return False
        return "[mypy]" in content
    return False


def _failure_detail(result: ReviewStepResult) -> str:
    fallback = ""
    for field in (result.stderr, result.stdout):
        if not field:
            continue
        for line in field.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if not fallback and stripped != "bringing up nodes...":
                fallback = stripped
            normalized = stripped.lower()
            if (
                stripped.startswith(("FAILED ", "ERROR ", "E   "))
                or " failed" in normalized
                or " error" in normalized
                or "would reformat" in normalized
            ):
                return stripped[:240]
    if fallback:
        return fallback[:240]
    return "Command returned non-zero exit status."
