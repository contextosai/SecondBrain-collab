"""startup_brief — orientation payload for a coding-agent session.

Mirrors Anthropic's required startup sequence: pwd → recent git history →
progress tail → next feature → presence of init.sh (the smoke entrypoint).
Pure read; never mutates the project. Returned as a structured dict so it
can be inlined into a system prompt or rendered for a human.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.agent.project_mode.bootstrap import (
    FEATURES_FILE_NAME,
    INIT_SCRIPT_NAME,
    PROGRESS_FILE_NAME,
    PROJECT_DIR_NAME,
)
from brain.agent.project_mode.features import Feature, FeatureStore


@dataclass
class StartupBrief:
    """Structured orientation payload for a coding-agent session."""

    pwd: str
    project_dir: str
    bootstrapped: bool
    init_script: str | None
    init_script_present: bool
    progress_tail: str
    recent_commits: list[str]
    next_feature: Feature | None
    feature_summary: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pwd": self.pwd,
            "project_dir": self.project_dir,
            "bootstrapped": self.bootstrapped,
            "init_script": self.init_script,
            "init_script_present": self.init_script_present,
            "progress_tail": self.progress_tail,
            "recent_commits": list(self.recent_commits),
            "next_feature": self.next_feature.to_dict() if self.next_feature else None,
            "feature_summary": dict(self.feature_summary),
        }


def startup_brief(
    root: Path,
    *,
    progress_tail_lines: int = 40,
    recent_commit_count: int = 10,
) -> StartupBrief:
    """Build a :class:`StartupBrief` for *root*.

    Safe to call on a non-bootstrapped directory: ``bootstrapped`` is False and
    feature/progress fields fall back to empty values.
    """
    root = Path(root).resolve()
    project_dir = root / PROJECT_DIR_NAME
    init_script = project_dir / INIT_SCRIPT_NAME
    progress_file = project_dir / PROGRESS_FILE_NAME
    features_file = project_dir / FEATURES_FILE_NAME

    bootstrapped = features_file.exists()
    init_present = init_script.exists()

    progress_tail = ""
    if progress_file.exists():
        try:
            text = progress_file.read_text(encoding="utf-8")
        except Exception:
            text = ""
        if text:
            tail_lines = text.splitlines()[-progress_tail_lines:]
            progress_tail = "\n".join(tail_lines)

    recent_commits = _recent_commits(root, n=recent_commit_count)

    store = FeatureStore(features_file)
    next_feat = store.next_incomplete() if bootstrapped else None
    summary = store.summary() if bootstrapped else {"total": 0, "passed": 0, "remaining": 0}

    return StartupBrief(
        pwd=str(root),
        project_dir=str(project_dir),
        bootstrapped=bootstrapped,
        init_script=str(init_script) if init_present else None,
        init_script_present=init_present,
        progress_tail=progress_tail,
        recent_commits=recent_commits,
        next_feature=next_feat,
        feature_summary=summary,
    )


def _recent_commits(root: Path, *, n: int) -> list[str]:
    """Return up to *n* recent commits as `<sha> <subject>` lines, or []."""
    if n <= 0:
        return []
    try:
        proc = subprocess.run(
            ["git", "log", f"-n{int(n)}", "--oneline", "--no-decorate"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return []
    if proc.returncode != 0:
        return []
    return [line for line in proc.stdout.splitlines() if line.strip()]
