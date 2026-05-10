"""Shared TODO/OPENLOOP/GFM-task scanners and resolvers.

Recognises three flavours of open work in vault markdown:

  * ``TODO: <text>``      — legacy SB convention
  * ``OPENLOOP: <text>``  — legacy SB convention (higher priority)
  * ``- [ ] <text>``      — GFM / Obsidian unchecked task
  * ``- [/] <text>``      — Obsidian "in-progress" task
  * ``- [!] <text>``      — Obsidian "important" task

Checked tasks (``- [x]``, ``- [X]``) are intentionally skipped — they're
already closed loops.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

_LEGACY_MARKER_RE = re.compile(r"(TODO|OPENLOOP):?\s*(.+)", re.IGNORECASE)
# GFM checkboxes: capture the inner state char + the body text.
# Indentation is tolerated, list bullet may be ``-`` or ``*``.
_GFM_TASK_RE = re.compile(r"^\s*[-*]\s\[(?P<state>[ /!])\]\s+(?P<body>.+)$")

_KIND_BASE_SCORE: dict[str, int] = {
    "OPENLOOP": 55,
    "TODO": 44,
    "TASK": 44,           # GFM `- [ ]`
    "TASK_DOING": 50,     # `- [/]` — already in progress
    "TASK_IMPORTANT": 60, # `- [!]` — explicitly flagged
}


def _priority_score(kind: str, mtime_days: int) -> int:
    """Higher score = more urgent to close."""
    base = _KIND_BASE_SCORE.get(kind.upper(), 44)
    if mtime_days > 90:
        return min(base + 25, 90)
    if mtime_days > 30:
        return base + 12
    return base


def _gfm_kind(state_char: str) -> str:
    if state_char == "/":
        return "TASK_DOING"
    if state_char == "!":
        return "TASK_IMPORTANT"
    return "TASK"


def scan_open_loops(vault_path: Path, limit: int = 100) -> list[dict]:
    now = time.time()
    items: list[dict] = []
    for md_file in Path(vault_path).rglob("*.md"):
        try:
            rel = str(md_file.relative_to(vault_path))
            try:
                mtime_days = max(0, int((now - md_file.stat().st_mtime) / 86400))
            except OSError:
                mtime_days = 0
            for line_no, line in enumerate(md_file.read_text(encoding="utf-8").splitlines(), 1):
                # Legacy SB markers take priority — they're explicit signals.
                legacy = _LEGACY_MARKER_RE.search(line)
                if legacy:
                    kind = legacy.group(1).upper()
                    items.append(
                        {
                            "path": rel,
                            "line": line_no,
                            "kind": kind,
                            "text": legacy.group(2).strip(),
                            "mtime_days": mtime_days,
                            "priority_score": _priority_score(kind, mtime_days),
                        }
                    )
                    if len(items) >= limit:
                        return items
                    continue

                # GFM / Obsidian checkbox tasks.
                gfm = _GFM_TASK_RE.match(line)
                if gfm:
                    kind = _gfm_kind(gfm.group("state"))
                    items.append(
                        {
                            "path": rel,
                            "line": line_no,
                            "kind": kind,
                            "text": gfm.group("body").strip(),
                            "mtime_days": mtime_days,
                            "priority_score": _priority_score(kind, mtime_days),
                        }
                    )
                    if len(items) >= limit:
                        return items
        except Exception:
            continue
    return items


def resolve_open_loops(
    vault_path: Path,
    *,
    indices: list[int] | None = None,
) -> list[dict]:
    """Replace TODO/OPENLOOP markers with DONE in vault markdown files.

    Args:
        vault_path: Root vault directory.
        indices: Optional 1-based indices into the scan results to resolve.
                 ``None`` means resolve all.

    Returns:
        List of resolved item dicts (path, line, kind, text).
    """
    items = scan_open_loops(vault_path, limit=500)
    if not items:
        return []

    if indices is not None:
        selected = []
        for i in indices:
            if 1 <= i <= len(items):
                selected.append(items[i - 1])
        items = selected

    if not items:
        return []

    # Group items by absolute file path for batch rewriting.
    by_file: dict[Path, list[dict]] = {}
    vault = Path(vault_path)
    for item in items:
        abs_path = vault / item["path"]
        by_file.setdefault(abs_path, []).append(item)

    resolved: list[dict] = []
    for file_path, file_items in by_file.items():
        try:
            lines = file_path.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue

        target_lines = {it["line"] for it in file_items}
        changed = False
        for line_no in target_lines:
            idx = line_no - 1
            if idx < 0 or idx >= len(lines):
                continue
            original = lines[idx]
            # Try legacy form first.
            new_line = _LEGACY_MARKER_RE.sub(r"DONE: \2", original)
            if new_line == original:
                # GFM / Obsidian checkbox: `- [ ]` / `- [/]` / `- [!]` → `- [x]`
                new_line = _GFM_TASK_RE.sub(
                    lambda m: m.group(0).replace(f"[{m.group('state')}]", "[x]", 1),
                    original,
                )
            if new_line != original:
                lines[idx] = new_line
                changed = True

        if changed:
            file_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            resolved.extend(file_items)

    return resolved
