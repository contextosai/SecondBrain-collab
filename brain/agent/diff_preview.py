"""Diff preview generation for file edits."""

from __future__ import annotations

import difflib
from pathlib import Path


def generate_diff(path: Path, new_content: str) -> str:
    """Generate unified diff between existing file and new content."""
    try:
        original = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except (OSError, UnicodeDecodeError):
        original = []
    new_lines = new_content.splitlines(keepends=True)
    diff = difflib.unified_diff(
        original,
        new_lines,
        fromfile=str(path),
        tofile=str(path),
        lineterm="",
    )
    return "\n".join(diff)


def generate_edit_diff(path: Path, old_text: str, new_text: str) -> str:
    """Generate unified diff for an edit (old_text -> new_text) within a file."""
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    diff = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=str(path),
        tofile=str(path),
        lineterm="",
    )
    return "\n".join(diff)


def colorize_diff(diff: str) -> str:
    """Add ANSI color codes to a unified diff string."""
    lines = []
    for line in diff.split("\n"):
        if line.startswith("+++") or line.startswith("---"):
            lines.append(f"\033[1m{line}\033[0m")  # bold
        elif line.startswith("+"):
            lines.append(f"\033[32m{line}\033[0m")  # green
        elif line.startswith("-"):
            lines.append(f"\033[31m{line}\033[0m")  # red
        elif line.startswith("@@"):
            lines.append(f"\033[36m{line}\033[0m")  # cyan
        else:
            lines.append(line)
    return "\n".join(lines)


def truncate_diff(diff: str, max_lines: int = 40) -> str:
    """Truncate diff to max_lines with a summary suffix."""
    lines = diff.split("\n")
    if len(lines) <= max_lines:
        return diff
    remaining = len(lines) - max_lines
    truncated = lines[:max_lines]
    truncated.append(f"... {remaining} more lines")
    return "\n".join(truncated)
