"""Generate an ambient context briefing about the repo.

``sb codebase context`` reads from the CodebaseIndex (Arc #1) and renders a
markdown document an agent can ingest at session start to get an overview of
the working repository — analogous to what a CLAUDE.md file does for Claude
Code, but generated from live introspection rather than hand-curated.
"""

from __future__ import annotations

import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from brain.codebase.index import CodebaseIndex
from brain.codebase.models import CodebaseFile


@dataclass
class PackageSummary:
    """A top-level package (first dotted component) and its modules."""

    name: str
    file_count: int
    total_symbols: int
    sample_modules: list[CodebaseFile] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "file_count": self.file_count,
            "total_symbols": self.total_symbols,
            "sample_modules": [
                {
                    "module": m.module_dotted,
                    "path": m.path,
                    "summary": (m.summary or m.docstring or "").strip().splitlines()[0:1],
                    "line_count": m.line_count,
                }
                for m in self.sample_modules
            ],
        }


@dataclass
class ContextDocument:
    """Composed document: header + ordered sections."""

    repo_root: str
    generated_at: str
    file_count: int
    symbol_count: int
    indexed_at: Optional[str]
    packages: list[PackageSummary]
    top_modules: list[CodebaseFile]
    recent_commits: list[str] = field(default_factory=list)
    focus: Optional[str] = None

    def to_dict(self) -> dict[str, object]:
        return {
            "repo_root": self.repo_root,
            "generated_at": self.generated_at,
            "file_count": self.file_count,
            "symbol_count": self.symbol_count,
            "indexed_at": self.indexed_at,
            "focus": self.focus,
            "packages": [p.to_dict() for p in self.packages],
            "top_modules": [
                {
                    "module": m.module_dotted,
                    "path": m.path,
                    "summary": (m.summary or m.docstring or "").strip(),
                }
                for m in self.top_modules
            ],
            "recent_commits": self.recent_commits,
        }

    def to_markdown(self) -> str:
        lines: list[str] = []
        title = "# Codebase Context"
        if self.focus:
            title += f" — focus: `{self.focus}`"
        lines.append(title)
        lines.append("")
        lines.append(
            f"_Generated {self.generated_at} from index of `{self.repo_root}` "
            f"(last indexed: {self.indexed_at or 'never'})._"
        )
        lines.append("")
        lines.append(f"**Files indexed:** {self.file_count}  ")
        lines.append(f"**Symbols indexed:** {self.symbol_count}")
        lines.append("")

        if self.packages:
            lines.append("## Top-level packages")
            lines.append("")
            for pkg in self.packages:
                lines.append(
                    f"- **`{pkg.name}/`** — {pkg.file_count} files, {pkg.total_symbols} symbols"
                )
                for m in pkg.sample_modules:
                    summary = (m.summary or m.docstring or "").strip().splitlines()
                    first = summary[0] if summary else ""
                    suffix = f" — {first}" if first else ""
                    lines.append(f"    - `{m.module_dotted}`{suffix}")
            lines.append("")

        if self.top_modules:
            lines.append("## Notable modules")
            lines.append("")
            for m in self.top_modules:
                summary = (m.summary or m.docstring or "").strip().splitlines()
                first = summary[0] if summary else "(no summary)"
                lines.append(f"- `{m.module_dotted}` ({m.path}) — {first}")
            lines.append("")

        if self.recent_commits:
            lines.append("## Recent commits")
            lines.append("")
            for c in self.recent_commits:
                lines.append(f"- {c}")
            lines.append("")

        return "\n".join(lines).rstrip() + "\n"


def _git_recent_commits(repo_root: Path, limit: int) -> list[str]:
    if limit <= 0:
        return []
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "log", f"-n{limit}", "--pretty=format:%h %s"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return [line for line in out.stdout.splitlines() if line.strip()]


def _all_files(index: CodebaseIndex, focus: Optional[str]) -> list[CodebaseFile]:
    rows = index._conn.execute(  # noqa: SLF001 — internal accessor
        "SELECT * FROM codebase_files ORDER BY path"
    ).fetchall()
    from brain.codebase.index import _row_to_file

    files = [_row_to_file(r) for r in rows]
    if focus:
        focus_lower = focus.lower()
        files = [
            f
            for f in files
            if (f.module_dotted and focus_lower in f.module_dotted.lower())
            or focus_lower in f.path.lower()
        ]
    return files


def _symbol_counts_per_file(index: CodebaseIndex) -> dict[str, int]:
    rows = index._conn.execute(  # noqa: SLF001
        "SELECT file_path, COUNT(*) AS c FROM codebase_symbols "
        "WHERE is_public = 1 GROUP BY file_path"
    ).fetchall()
    return {r["file_path"]: r["c"] for r in rows}


def build_context_document(
    index: CodebaseIndex,
    *,
    repo_root: Path,
    focus: Optional[str] = None,
    max_packages: int = 12,
    samples_per_package: int = 5,
    max_top_modules: int = 15,
    recent_commits: int = 10,
) -> ContextDocument:
    """Assemble a ContextDocument from the live index."""
    files = _all_files(index, focus)
    sym_counts = _symbol_counts_per_file(index)
    stats = index.stats()

    by_package: dict[str, list[CodebaseFile]] = defaultdict(list)
    for f in files:
        if not f.module_dotted:
            continue
        head = f.module_dotted.split(".", 1)[0]
        by_package[head].append(f)

    packages: list[PackageSummary] = []
    for name, pkg_files in by_package.items():
        scored = sorted(
            pkg_files,
            key=lambda f: (sym_counts.get(f.path, 0), -len(f.path)),
            reverse=True,
        )
        packages.append(
            PackageSummary(
                name=name,
                file_count=len(pkg_files),
                total_symbols=sum(sym_counts.get(f.path, 0) for f in pkg_files),
                sample_modules=scored[:samples_per_package],
            )
        )
    packages.sort(key=lambda p: p.file_count, reverse=True)
    packages = packages[:max_packages]

    top_modules = sorted(
        files,
        key=lambda f: (sym_counts.get(f.path, 0), bool(f.summary or f.docstring)),
        reverse=True,
    )[:max_top_modules]

    return ContextDocument(
        repo_root=str(repo_root),
        generated_at=datetime.now(timezone.utc).isoformat(),
        file_count=stats.file_count,
        symbol_count=stats.symbol_count,
        indexed_at=stats.last_indexed_at,
        packages=packages,
        top_modules=top_modules,
        recent_commits=_git_recent_commits(repo_root, recent_commits),
        focus=focus,
    )
