"""Path allowlists and validation helpers for autotune."""

from __future__ import annotations

import os
from pathlib import Path

from brain.autotune.schemas import LaneSpec, LaneValidationResult


def validate_lane_spec(
    *,
    spec: LaneSpec,
    repo_root: Path,
    evaluator_exists: bool,
    git_root: str | None,
    clean_worktree: bool | None,
) -> LaneValidationResult:
    issues: list[str] = []
    warnings: list[str] = []

    for pattern in spec.mutable_paths:
        if not _pattern_exists(repo_root, pattern):
            issues.append(f"mutable path does not resolve: {pattern}")

    for pattern in spec.frozen_paths:
        if not _pattern_exists(repo_root, pattern):
            warnings.append(f"frozen path does not resolve today: {pattern}")

    if _patterns_overlap(repo_root, spec.mutable_paths, spec.frozen_paths):
        issues.append("mutable_paths and frozen_paths resolve to overlapping files")

    if not evaluator_exists:
        issues.append(f"evaluator is not registered: {spec.evaluator}")

    if git_root is None:
        issues.append("repository is not inside a git worktree")
    elif clean_worktree is False:
        warnings.append("git working tree is not clean; non-dry-run execution will be blocked")

    if not spec.enabled:
        warnings.append("lane is disabled and cannot be run until enabled")

    return LaneValidationResult(
        lane=spec.name,
        ok=not issues,
        issues=issues,
        warnings=warnings,
        git_root=git_root,
        clean_worktree=clean_worktree,
    )


def enforce_mutable_paths(*, repo_root: Path, spec: LaneSpec, files: list[str]) -> bool:
    return all(is_mutable_path(repo_root=repo_root, spec=spec, file_path=item) for item in files)


def is_mutable_path(*, repo_root: Path, spec: LaneSpec, file_path: str) -> bool:
    candidate = Path(file_path)
    try:
        rel_path = _relative_path(
            repo_root, candidate if candidate.is_absolute() else (repo_root / candidate)
        )
    except ValueError:
        return False
    return any(_matches_pattern(rel_path, pattern) for pattern in spec.mutable_paths)


def summarize_diff(*, files_touched: list[str], lines_added: int, lines_removed: int) -> list[str]:
    lines = [
        f"files_touched={len(files_touched)}",
        f"lines_added={lines_added}",
        f"lines_removed={lines_removed}",
    ]
    for path in files_touched[:8]:
        lines.append(path)
    return lines


def _pattern_exists(repo_root: Path, pattern: str) -> bool:
    if any(token in pattern for token in "*?["):
        return any(repo_root.glob(pattern))
    return (repo_root / pattern).exists()


def _patterns_overlap(repo_root: Path, mutable: list[str], frozen: list[str]) -> bool:
    mutable_files = _expand_patterns(repo_root, mutable)
    frozen_files = _expand_patterns(repo_root, frozen)
    return bool(mutable_files & frozen_files)


def _expand_patterns(repo_root: Path, patterns: list[str]) -> set[str]:
    expanded: set[str] = set()
    for pattern in patterns:
        if any(token in pattern for token in "*?["):
            for path in repo_root.glob(pattern):
                if path.is_file():
                    expanded.add(_relative_path(repo_root, path))
        else:
            path = repo_root / pattern
            if path.is_file():
                expanded.add(_relative_path(repo_root, path))
    return expanded


def _matches_pattern(rel_path: str, pattern: str) -> bool:
    normalized = rel_path.replace(os.sep, "/")
    return Path(normalized).match(pattern)


def _relative_path(repo_root: Path, path: Path) -> str:
    resolved_root = repo_root.resolve()
    resolved_path = path.resolve()
    return str(resolved_path.relative_to(resolved_root)).replace(os.sep, "/")
