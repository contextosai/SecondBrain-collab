"""CodebaseSensor — walk a repo and emit (file, symbol) records."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Optional

from brain.codebase.models import CodebaseFile, CodebaseSymbol
from brain.codebase.parser import (
    derive_module_dotted,
    make_codebase_file,
    parse_python_source,
)

log = logging.getLogger(__name__)


_DEFAULT_EXCLUDES = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        ".tox",
        "build",
        "dist",
        ".idea",
        ".vscode",
    }
)


@dataclass
class SensorReport:
    """Summary of a sensor sweep."""

    files_scanned: int = 0
    files_parsed: int = 0
    files_skipped: int = 0
    symbols_found: int = 0
    syntax_errors: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass
class SensorResult:
    """A single parsed file plus its symbols."""

    file: CodebaseFile
    symbols: list[CodebaseSymbol]


class CodebaseSensor:
    """Walks a repo directory and yields parsed file records."""

    def __init__(
        self,
        repo_root: Path,
        *,
        excludes: Optional[Iterable[str]] = None,
        max_file_bytes: int = 1_000_000,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.excludes = frozenset(excludes) if excludes is not None else _DEFAULT_EXCLUDES
        self.max_file_bytes = max_file_bytes

    def _is_excluded(self, path: Path) -> bool:
        rel_parts = path.relative_to(self.repo_root).parts
        return any(part in self.excludes for part in rel_parts)

    def iter_python_files(self) -> Iterator[Path]:
        for path in self.repo_root.rglob("*.py"):
            if not path.is_file():
                continue
            if self._is_excluded(path):
                continue
            yield path

    def scan(self, report: Optional[SensorReport] = None) -> Iterator[SensorResult]:
        """Walk the repo and yield ``SensorResult`` per parseable file.

        ``report``, if provided, is populated as a side effect.
        """
        report = report if report is not None else SensorReport()
        for abs_path in self.iter_python_files():
            report.files_scanned += 1
            try:
                if abs_path.stat().st_size > self.max_file_bytes:
                    report.files_skipped += 1
                    continue
                raw = abs_path.read_bytes()
                source = raw.decode("utf-8", errors="replace")
            except OSError as exc:
                report.files_skipped += 1
                report.errors.append(f"{abs_path}: {exc}")
                continue

            rel = abs_path.relative_to(self.repo_root).as_posix()
            module_dotted = derive_module_dotted(rel)
            module_doc, symbols = parse_python_source(
                source,
                file_path=rel,
                module_dotted=module_dotted,
            )
            if module_doc is None and not symbols and source.strip():
                # Likely syntax error; the parser returned the empty tuple.
                report.syntax_errors += 1
            file_record = make_codebase_file(
                repo_root=self.repo_root,
                abs_path=abs_path,
                module_dotted=module_dotted,
                docstring=module_doc,
            )
            report.files_parsed += 1
            report.symbols_found += len(symbols)
            yield SensorResult(file=file_record, symbols=symbols)
