"""Shared filesystem and parsing helpers for harness quality checks."""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path
from typing import Sequence


SOURCE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".md",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".swift",
}

SKIP_DIR_SEGMENTS = {
    ".git",
    ".mypy_cache",
    ".obsidian",
    ".pytest_cache",
    ".ruff_cache",
    ".secondbrain",
    ".smart-env",
    ".sb",
    ".tox",
    ".venv",
    "__pycache__",
    "backups",
    "build",
    "dist",
    "htmlcov",
    "logs",
    "node_modules",
    "out",
    "site",
    "vault",
    "venv",
}


def read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def line_count(path: Path) -> int:
    return len(read_lines(path))


def window(lines: Sequence[str], line_number: int, *, radius: int = 2) -> str:
    start = max(0, line_number - 1 - radius)
    stop = min(len(lines), line_number + radius)
    return "\n".join(lines[start:stop])


def relative_to(path: Path, root: Path) -> Path:
    try:
        return path.resolve().relative_to(root.resolve())
    except ValueError:
        return Path(path.name)


def stable_id(*parts: str) -> str:
    payload = "|".join(parts)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    prefix = re.sub(r"[^a-zA-Z0-9:_-]+", "-", parts[0] if parts else "harness").strip("-")
    return f"{prefix}:{digest}"


def severity_rank(severity: str) -> int:
    return {"critical": 0, "error": 1, "warning": 2, "info": 3}.get(severity, 4)


def python_string_list(path: Path, variable: str) -> set[str]:
    text = read_text(path)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    for node in tree.body:
        value: ast.AST | None = None
        if isinstance(node, ast.Assign):
            if any(
                isinstance(target, ast.Name) and target.id == variable for target in node.targets
            ):
                value = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == variable:
                value = node.value
        if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            return {str(item.value) for item in value.elts if isinstance(item, ast.Constant)}
    return set()


def typescript_set_strings(path: Path, variable: str) -> set[str]:
    text = read_text(path)
    match = re.search(
        rf"{re.escape(variable)}\s*=\s*new\s+Set\s*\(\s*\[(?P<body>.*?)\]\s*\)",
        text,
        flags=re.DOTALL,
    )
    if not match:
        return set()
    out: set[str] = set()
    for double_quoted, single_quoted in re.findall(r'"([^"]+)"|\'([^\']+)\'', match.group("body")):
        out.add(double_quoted or single_quoted)
    return out
