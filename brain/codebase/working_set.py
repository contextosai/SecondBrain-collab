"""WorkingSet — files and symbols the current run is touching.

Attached to ``brain.kernel.RunContext.working_set``. Tools that read or modify
source files call ``ws.touch_file(path, reason=...)``; reasoners that resolve
a symbol call ``ws.touch_symbol(qualified_name)``.  The aggregate becomes a
"what is this run looking at right now" snapshot the agent can reason over.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Optional


_VALID_REASONS = frozenset(
    {
        "read",
        "edit",
        "create",
        "delete",
        "inspect",
        "match",
        "context",
    }
)


@dataclass
class WorkingSetEntry:
    """One file or symbol the run has touched."""

    key: str  # path for files, qualified name for symbols
    kind: str  # "file" or "symbol"
    first_touched_at: str
    last_touched_at: str
    touch_count: int = 1
    reasons: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "kind": self.kind,
            "first_touched_at": self.first_touched_at,
            "last_touched_at": self.last_touched_at,
            "touch_count": self.touch_count,
            "reasons": sorted(self.reasons),
        }


@dataclass
class WorkingSetSnapshot:
    """A point-in-time view of the working set."""

    files: list[WorkingSetEntry]
    symbols: list[WorkingSetEntry]

    def to_dict(self) -> dict[str, object]:
        return {
            "files": [e.to_dict() for e in self.files],
            "symbols": [e.to_dict() for e in self.symbols],
            "file_count": len(self.files),
            "symbol_count": len(self.symbols),
        }


class WorkingSet:
    """Thread-safe, bounded LRU of files and symbols touched in this run."""

    def __init__(self, max_files: int = 64, max_symbols: int = 128) -> None:
        self.max_files = max_files
        self.max_symbols = max_symbols
        self._files: "OrderedDict[str, WorkingSetEntry]" = OrderedDict()
        self._symbols: "OrderedDict[str, WorkingSetEntry]" = OrderedDict()
        self._lock = threading.Lock()

    # ── mutators ────────────────────────────────────────────────────────

    def touch_file(self, path: str, *, reason: str = "read") -> None:
        if reason not in _VALID_REASONS:
            raise ValueError(f"Invalid reason '{reason}'; expected one of {sorted(_VALID_REASONS)}")
        self._touch(self._files, path, kind="file", reason=reason, cap=self.max_files)

    def touch_symbol(self, qualified_name: str, *, reason: str = "inspect") -> None:
        if reason not in _VALID_REASONS:
            raise ValueError(f"Invalid reason '{reason}'; expected one of {sorted(_VALID_REASONS)}")
        self._touch(
            self._symbols,
            qualified_name,
            kind="symbol",
            reason=reason,
            cap=self.max_symbols,
        )

    def touch_files(self, paths: Iterable[str], *, reason: str = "read") -> None:
        for p in paths:
            self.touch_file(p, reason=reason)

    def touch_symbols(self, names: Iterable[str], *, reason: str = "inspect") -> None:
        for n in names:
            self.touch_symbol(n, reason=reason)

    def _touch(
        self,
        bucket: "OrderedDict[str, WorkingSetEntry]",
        key: str,
        *,
        kind: str,
        reason: str,
        cap: int,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing = bucket.get(key)
            if existing is None:
                entry = WorkingSetEntry(
                    key=key,
                    kind=kind,
                    first_touched_at=now,
                    last_touched_at=now,
                    touch_count=1,
                    reasons={reason},
                )
                bucket[key] = entry
            else:
                existing.last_touched_at = now
                existing.touch_count += 1
                existing.reasons.add(reason)
                bucket.move_to_end(key)
            while len(bucket) > cap:
                bucket.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._files.clear()
            self._symbols.clear()

    # ── reads ───────────────────────────────────────────────────────────

    def file_paths(self) -> list[str]:
        with self._lock:
            return list(self._files.keys())

    def symbol_names(self) -> list[str]:
        with self._lock:
            return list(self._symbols.keys())

    def get_file_entry(self, path: str) -> Optional[WorkingSetEntry]:
        with self._lock:
            return self._files.get(path)

    def snapshot(self) -> WorkingSetSnapshot:
        with self._lock:
            return WorkingSetSnapshot(
                files=list(self._files.values()),
                symbols=list(self._symbols.values()),
            )

    def to_dict(self) -> dict[str, object]:
        return self.snapshot().to_dict()

    def __len__(self) -> int:
        with self._lock:
            return len(self._files) + len(self._symbols)
