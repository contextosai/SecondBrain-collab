"""bootstrap_project — initializer-agent equivalent for project-mode.

Idempotent: a second call on an already-bootstrapped project is a no-op except
for returning the existing layout. Never destructive: refuses to overwrite files
that already exist.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from brain.agent.project_mode.features import Feature, FeatureStore


PROJECT_DIR_NAME = ".sb"
INIT_SCRIPT_NAME = "init.sh"
FEATURES_FILE_NAME = "features.json"
PROGRESS_FILE_NAME = "progress.md"
BEHAVIOR_REPLAY_FILE_NAME = "behavior_replay.yaml"


_DEFAULT_INIT_SH = """#!/usr/bin/env bash
# Project-mode init script — runs at the start of every coding-agent session.
# Override this file to start your dev server, seed the database, etc.
set -euo pipefail

echo "[init.sh] no project-specific bootstrap configured yet"
echo "[init.sh] edit .sb/init.sh to start your dev server, seed data, etc."
"""


_DEFAULT_PROGRESS_TEMPLATE = """# Project progress — {name}

Created by `sb project init`. Coding-agent sessions append entries to this file
at the end of every session: what was worked on, what completed, what state the
repo was left in. Read this first when you start a session.

---
"""


_DEFAULT_BEHAVIOR_REPLAY = """# Behavior replay skeleton
#
# Use this file for agent behavior expectations that should become quality
# replay cases or scenario evals. Do not encode open-ended model prose as brittle
# pytest assertions.
schema_version: 1
behavior_cases:
  - id: behavior_placeholder
    status: proposed
    surface: repl_prompt
    prompt: "Replace with the user request or failure signature."
    expected_behavior:
      - "Describe the durable behavior to preserve."
    evidence:
      trace_id: ""
      session_id: ""
      quality_run_id: ""
      replay_case_id: ""
    promotion:
      command: "sb quality replay-create --trace-id <trace-id> --json"
"""


@dataclass
class BootstrapResult:
    """Summary of what `bootstrap_project` did (or skipped)."""

    project_dir: Path
    init_script: Path
    features_file: Path
    progress_file: Path
    behavior_replay_file: Path
    created: bool
    dry_run: bool = False
    git_initialised: bool = False
    git_committed: bool = False
    skipped_reason: str = ""
    initial_features: list[Feature] = field(default_factory=list)
    planned_files: list[Path] = field(default_factory=list)


@dataclass
class ProjectEnhanceResult:
    """Summary of additive project-mode scaffold updates."""

    project_dir: Path
    dry_run: bool = False
    bootstrapped: bool = False
    created_files: list[Path] = field(default_factory=list)
    planned_files: list[Path] = field(default_factory=list)
    skipped_reason: str = ""


def bootstrap_project(
    root: Path,
    *,
    name: str = "",
    initial_features: Sequence[Feature] | None = None,
    do_git_commit: bool = True,
    dry_run: bool = False,
) -> BootstrapResult:
    """Set up `.sb/` scaffolding under *root* for project-mode coding agents.

    Args:
        root: project root directory (will be created if missing).
        name: human-readable project name; used in the progress file header.
        initial_features: optional seed list; defaults to a single placeholder.
        do_git_commit: when True, runs `git init` (if needed) + commits the
            scaffolding files. Disabled in tests that don't need git.

    Returns a :class:`BootstrapResult` describing what was created.
    """
    root = Path(root).resolve()
    project_dir = root / PROJECT_DIR_NAME
    init_script = project_dir / INIT_SCRIPT_NAME
    features_file = project_dir / FEATURES_FILE_NAME
    progress_file = project_dir / PROGRESS_FILE_NAME
    behavior_replay_file = project_dir / BEHAVIOR_REPLAY_FILE_NAME
    planned_files = [init_script, features_file, progress_file, behavior_replay_file]

    if features_file.exists():
        # Already bootstrapped — short-circuit, do nothing destructive.
        return BootstrapResult(
            project_dir=project_dir,
            init_script=init_script,
            features_file=features_file,
            progress_file=progress_file,
            behavior_replay_file=behavior_replay_file,
            created=False,
            dry_run=dry_run,
            skipped_reason="already_bootstrapped",
            initial_features=FeatureStore(features_file).load(),
            planned_files=[],
        )

    seed = (
        list(initial_features)
        if initial_features
        else [
            Feature(
                id="feat_placeholder",
                description="Replace this with a real, end-to-end testable feature.",
                category="functional",
                steps=[
                    "Describe what the user does",
                    "Describe what they should observe",
                ],
                passes=False,
            )
        ]
    )

    if dry_run:
        return BootstrapResult(
            project_dir=project_dir,
            init_script=init_script,
            features_file=features_file,
            progress_file=progress_file,
            behavior_replay_file=behavior_replay_file,
            created=False,
            dry_run=True,
            initial_features=seed,
            planned_files=planned_files,
        )

    root.mkdir(parents=True, exist_ok=True)
    project_dir.mkdir(parents=True, exist_ok=True)

    # init.sh — make it executable on POSIX.
    init_script.write_text(_DEFAULT_INIT_SH, encoding="utf-8")
    try:
        init_script.chmod(0o755)
    except OSError:
        pass

    # progress.md
    progress_file.write_text(
        _DEFAULT_PROGRESS_TEMPLATE.format(name=name or root.name),
        encoding="utf-8",
    )

    behavior_replay_file.write_text(_DEFAULT_BEHAVIOR_REPLAY, encoding="utf-8")

    # features.json — at least one placeholder so the agent can immediately see
    # what the file looks like.
    FeatureStore(features_file).save(seed)

    git_initialised = False
    git_committed = False
    if do_git_commit:
        git_initialised, git_committed = _ensure_git_commit(root, project_dir, name)

    return BootstrapResult(
        project_dir=project_dir,
        init_script=init_script,
        features_file=features_file,
        progress_file=progress_file,
        behavior_replay_file=behavior_replay_file,
        created=True,
        dry_run=False,
        git_initialised=git_initialised,
        git_committed=git_committed,
        initial_features=seed,
        planned_files=planned_files,
    )


def enhance_project(
    root: Path,
    *,
    dry_run: bool = False,
) -> ProjectEnhanceResult:
    """Add missing non-destructive project-mode scaffold files.

    This is intentionally narrow: it only writes files that are absent and leaves
    user-edited files untouched.
    """
    root = Path(root).resolve()
    project_dir = root / PROJECT_DIR_NAME
    features_file = project_dir / FEATURES_FILE_NAME
    behavior_replay_file = project_dir / BEHAVIOR_REPLAY_FILE_NAME

    if not features_file.exists():
        return ProjectEnhanceResult(
            project_dir=project_dir,
            dry_run=dry_run,
            bootstrapped=False,
            skipped_reason="not_bootstrapped",
        )

    missing: list[tuple[Path, str]] = []
    if not behavior_replay_file.exists():
        missing.append((behavior_replay_file, _DEFAULT_BEHAVIOR_REPLAY))

    planned_files = [path for path, _ in missing]
    if dry_run:
        return ProjectEnhanceResult(
            project_dir=project_dir,
            dry_run=True,
            bootstrapped=True,
            planned_files=planned_files,
            skipped_reason="" if planned_files else "up_to_date",
        )

    created: list[Path] = []
    for path, content in missing:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        created.append(path)

    return ProjectEnhanceResult(
        project_dir=project_dir,
        dry_run=False,
        bootstrapped=True,
        created_files=created,
        planned_files=planned_files,
        skipped_reason="" if created else "up_to_date",
    )


# ---------------------------------------------------------------------------
# Git plumbing
# ---------------------------------------------------------------------------


def _run(cmd: list[str], cwd: Path) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, check=False)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _is_git_repo(root: Path) -> bool:
    rc, _ = _run(["git", "rev-parse", "--is-inside-work-tree"], cwd=root)
    return rc == 0


def _git_config_value(root: Path, key: str) -> str:
    rc, out = _run(["git", "config", "--get", key], cwd=root)
    return out.strip() if rc == 0 else ""


def _ensure_git_commit(root: Path, project_dir: Path, name: str) -> tuple[bool, bool]:
    """Initialise git if needed, then commit the .sb/ scaffolding.

    Returns ``(git_initialised, git_committed)``. Best-effort — failures here
    do not abort the bootstrap; the on-disk artefacts are still useful.
    """
    git_initialised = False
    if not _is_git_repo(root):
        rc, _ = _run(["git", "init", "-q"], cwd=root)
        if rc != 0:
            return False, False
        git_initialised = True

    rel = project_dir.relative_to(root)
    rc, _ = _run(["git", "add", str(rel)], cwd=root)
    if rc != 0:
        return git_initialised, False

    config_args: list[str] = []
    if not _git_config_value(root, "user.name"):
        config_args.extend(["-c", "user.name=SecondBrain"])
    if not _git_config_value(root, "user.email"):
        config_args.extend(["-c", "user.email=secondbrain@example.invalid"])

    msg = f"chore(project): bootstrap project-mode scaffolding for {name or root.name}"
    rc, out = _run(["git", *config_args, "commit", "-q", "-m", msg], cwd=root)
    # Commit can legitimately fail if there's nothing to commit (e.g. files were
    # already tracked but unchanged) — treat that as "not committed" without
    # raising.
    return git_initialised, rc == 0
