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

from brain.utils.hidden_paths import is_hidden_path

# Anchor legacy markers to line-start (with optional list/comment prefix) and
# require word boundaries on TODO/OPENLOOP so prose words like "leptodon" or
# "openloopless" no longer match.
_LEGACY_MARKER_RE = re.compile(
    r"^(?P<lead>\s*(?:[-*#]\s+)?)(?P<kind>TODO|OPENLOOP)\b:?\s*(?P<body>.+)$",
    re.IGNORECASE,
)
# GFM checkboxes: capture the inner state char + the body text.
# Indentation is tolerated, list bullet may be ``-`` or ``*``.
_GFM_TASK_RE = re.compile(r"^\s*[-*]\s\[(?P<state>[ /!])\]\s+(?P<body>.+)$")

# Lines longer than this are almost always log dumps, encoded JSON blobs, or
# PDF-extraction garbage rather than authored todos — drop them outright.
_MAX_BODY_LEN = 280

_KIND_BASE_SCORE: dict[str, int] = {
    "OPENLOOP": 55,
    "TODO": 44,
    "TASK": 44,  # GFM `- [ ]`
    "TASK_DOING": 50,  # `- [/]` — already in progress
    "TASK_IMPORTANT": 60,  # `- [!]` — explicitly flagged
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
    seen: set[tuple[str, str]] = set()  # (path, normalized text) dedup key
    for md_file in Path(vault_path).rglob("*.md"):
        if is_hidden_path(md_file, Path(vault_path)):  # .trash holds deleted notes
            continue
        try:
            rel = str(md_file.relative_to(vault_path))
            try:
                mtime_days = max(0, int((now - md_file.stat().st_mtime) / 86400))
            except OSError:
                mtime_days = 0
            for line_no, line in enumerate(md_file.read_text(encoding="utf-8").splitlines(), 1):
                # Legacy SB markers take priority — they're explicit signals.
                legacy = _LEGACY_MARKER_RE.match(line)
                if legacy:
                    kind = legacy.group("kind").upper()
                    body = legacy.group("body").strip()
                    if _is_garbage(body):
                        continue
                    norm = _norm_key(body)
                    if (rel, norm) in seen:
                        continue
                    seen.add((rel, norm))
                    items.append(
                        {
                            "path": rel,
                            "line": line_no,
                            "kind": kind,
                            "text": body,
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
                    body = gfm.group("body").strip()
                    if _is_garbage(body):
                        continue
                    norm = _norm_key(body)
                    if (rel, norm) in seen:
                        continue
                    seen.add((rel, norm))
                    items.append(
                        {
                            "path": rel,
                            "line": line_no,
                            "kind": kind,
                            "text": body,
                            "mtime_days": mtime_days,
                            "priority_score": _priority_score(kind, mtime_days),
                        }
                    )
                    if len(items) >= limit:
                        return items
        except Exception:
            continue
    return items


def _norm_key(text: str) -> str:
    """Whitespace/punctuation-collapsed lowercase key for dedup."""
    return re.sub(r"\W+", " ", text.lower()).strip()


def _is_garbage(body: str) -> bool:
    """Reject bodies that obviously aren't authored todos.

    Catches three things the real vault produces:
      * Encoded JSON/log dumps that arrive on a single line and exceed the
        max body length (PDF extraction frequently produces these).
      * Lines starting with structural metadata markers — frontmatter keys,
        bracketed citations like ``[[Page 1]]``, source URIs.
      * Empty/whitespace-only bodies after stripping.
    """
    if not body or not body.strip():
        return True
    if len(body) > _MAX_BODY_LEN:
        return True
    head = body.lstrip()
    if head.startswith(("[[", "http://", "https://", "file://")):
        return True
    return False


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
            with file_path.open(encoding="utf-8", newline="") as handle:  # keep line endings
                lines = handle.read().splitlines(keepends=True)
        except Exception:
            continue

        target_lines = {it["line"] for it in file_items}
        changed = False
        for line_no in target_lines:
            idx = line_no - 1
            if idx < 0 or idx >= len(lines):
                continue
            original = lines[idx].splitlines()[0]
            # Try legacy form first.
            new_line = _LEGACY_MARKER_RE.sub(r"\g<lead>DONE: \g<body>", original)
            if new_line == original:
                # GFM / Obsidian checkbox: `- [ ]` / `- [/]` / `- [!]` → `- [x]`
                new_line = _GFM_TASK_RE.sub(
                    lambda m: m.group(0).replace(f"[{m.group('state')}]", "[x]", 1),
                    original,
                )
            if new_line != original:
                lines[idx] = new_line + lines[idx][len(original) :]
                changed = True

        if changed:
            with file_path.open("w", encoding="utf-8", newline="") as handle:
                handle.write("".join(lines))
            resolved.extend(file_items)

    return resolved
