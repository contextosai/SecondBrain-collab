"""Enrich a WorkingSet with metadata from the CodebaseIndex.

The cognitive layers don't want raw "I touched x.py" entries — they want
"x.py is module brain.foo.bar, has 3 public classes, summary is …".  This
module joins the live WorkingSet against the persistent CodebaseIndex.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from brain.codebase.index import CodebaseIndex
from brain.codebase.models import CodebaseFile, CodebaseSymbol
from brain.codebase.working_set import WorkingSet, WorkingSetEntry


@dataclass
class FileContext:
    """A file in the working set, with index metadata if available."""

    entry: WorkingSetEntry
    file: Optional[CodebaseFile] = None
    public_symbols: list[CodebaseSymbol] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.entry.key,
            "reasons": sorted(self.entry.reasons),
            "touch_count": self.entry.touch_count,
            "module": self.file.module_dotted if self.file else None,
            "summary": (self.file.summary if self.file else None)
            or (self.file.docstring if self.file else None),
            "line_count": self.file.line_count if self.file else None,
            "public_symbols": [
                {
                    "name": s.name,
                    "qualified_name": s.qualified_name,
                    "kind": s.kind.value,
                    "line": s.line_start,
                }
                for s in self.public_symbols
            ],
        }


@dataclass
class WorkingSetContext:
    """Enriched view of a WorkingSet."""

    files: list[FileContext]
    symbols_extra: list[CodebaseSymbol]  # symbols touched by name but not in any tracked file
    unknown_files: list[str]  # working-set paths the index has no record of

    def to_dict(self) -> dict[str, object]:
        return {
            "files": [fc.to_dict() for fc in self.files],
            "symbols_extra": [
                {
                    "name": s.name,
                    "qualified_name": s.qualified_name,
                    "kind": s.kind.value,
                    "file_path": s.file_path,
                    "line": s.line_start,
                }
                for s in self.symbols_extra
            ],
            "unknown_files": self.unknown_files,
            "file_count": len(self.files),
            "unknown_count": len(self.unknown_files),
        }

    def to_markdown(self) -> str:
        """Compact markdown rendering suitable for LLM system context."""
        if not self.files and not self.symbols_extra:
            return "_(working set is empty)_"
        lines: list[str] = []
        if self.files:
            lines.append("### Files in working set")
            for fc in self.files:
                module = fc.file.module_dotted if fc.file else "(unindexed)"
                summary_text = (
                    (fc.file.summary if fc.file else None)
                    or (fc.file.docstring if fc.file else None)
                    or ""
                ).strip()
                first_line = summary_text.splitlines()[0] if summary_text else ""
                reason_str = ",".join(sorted(fc.entry.reasons))
                lines.append(f"- `{fc.entry.key}` — {module} [{reason_str}]")
                if first_line:
                    lines.append(f"  - {first_line}")
                if fc.public_symbols:
                    sym_str = ", ".join(f"{s.name}:{s.line_start}" for s in fc.public_symbols[:6])
                    lines.append(f"  - symbols: {sym_str}")
        if self.symbols_extra:
            lines.append("")
            lines.append("### Other symbols touched")
            for s in self.symbols_extra:
                lines.append(
                    f"- `{s.qualified_name}` ({s.kind.value}) — {s.file_path}:{s.line_start}"
                )
        return "\n".join(lines)


def enrich(
    working_set: WorkingSet,
    index: CodebaseIndex,
    *,
    symbols_per_file: int = 6,
) -> WorkingSetContext:
    """Look up index metadata for everything in ``working_set``."""
    snap = working_set.snapshot()

    file_contexts: list[FileContext] = []
    unknown_files: list[str] = []
    file_paths_with_index: set[str] = set()

    for entry in snap.files:
        file_record = index.get_file(entry.key)
        if file_record is None:
            unknown_files.append(entry.key)
            file_contexts.append(FileContext(entry=entry, file=None, public_symbols=[]))
            continue
        file_paths_with_index.add(entry.key)
        public_syms = index.symbols_for_file(entry.key, public_only=True, limit=symbols_per_file)
        file_contexts.append(FileContext(entry=entry, file=file_record, public_symbols=public_syms))

    extras: list[CodebaseSymbol] = []
    seen_qualified: set[str] = set()
    for sym_entry in snap.symbols:
        hit = index.find_symbol_exact(sym_entry.key)
        if hit is None:
            continue
        if hit.file_path in file_paths_with_index:
            continue
        if hit.symbol.qualified_name in seen_qualified:
            continue
        seen_qualified.add(hit.symbol.qualified_name)
        extras.append(hit.symbol)

    return WorkingSetContext(
        files=file_contexts,
        symbols_extra=extras,
        unknown_files=unknown_files,
    )
