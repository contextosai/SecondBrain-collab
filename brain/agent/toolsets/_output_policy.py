"""Tool-output shaping policies — line-numbered windows + overflow caps.

These helpers exist because raw tool output (whole files, thousands of grep matches,
giant directory listings) is the single biggest source of context pollution in
agent loops. Shaping output at the tool boundary forces the model to refine
queries instead of drowning in noise.

Pure functions, no I/O. Safe to import from any toolset module.
"""

from __future__ import annotations

from typing import Any, Iterable, TypeVar

DEFAULT_VIEW_WINDOW = 100
"""Default number of lines returned by a stateful file viewer."""

DEFAULT_LIST_CAP = 200
"""Default maximum entries returned by a directory/list-style tool."""


def format_lines(content: str, *, start_line: int) -> str:
    """Prepend a fixed-gutter, 1-based line number to each line of *content*.

    The gutter width is computed from the highest line number in the slice so
    columns line up regardless of file size:

        >>> print(format_lines("a\\nb\\nc", start_line=1))
        1: a
        2: b
        3: c
    """
    lines = content.splitlines()
    if not lines:
        return ""
    end_line = start_line + len(lines) - 1
    width = max(2, len(str(end_line)))
    out: list[str] = []
    for i, line in enumerate(lines):
        out.append(f"{str(start_line + i).rjust(width)}: {line}")
    return "\n".join(out)


def window_file(
    full_text: str,
    *,
    start_line: int | None,
    end_line: int | None,
    default_window: int = DEFAULT_VIEW_WINDOW,
) -> dict[str, Any]:
    """Return a windowed slice of *full_text* with line-number metadata.

    Behaviour:
      - explicit ``end_line`` is honoured exactly (no truncation, no hint).
      - explicit ``start_line`` only → window of ``default_window`` from there.
      - no explicit range → window of ``default_window`` from line 1.

    Returns a dict with keys: ``content`` (line-numbered), ``view_start``,
    ``view_end``, ``total_lines``, ``truncated`` (bool), ``next_cursor`` (int|None),
    ``hint`` (str — present iff truncated).
    """
    raw_lines = full_text.splitlines()
    total = len(raw_lines)
    if total == 0:
        return {
            "content": "",
            "view_start": 1,
            "view_end": 0,
            "total_lines": 0,
            "truncated": False,
            "next_cursor": None,
        }

    explicit_end = end_line is not None
    s = max(1, int(start_line)) if start_line is not None else 1
    s = min(s, total)
    if explicit_end:
        e = max(s, min(int(end_line), total))
    else:
        e = min(s + default_window - 1, total)

    slice_lines = raw_lines[s - 1 : e]
    numbered = format_lines("\n".join(slice_lines), start_line=s)
    truncated = (not explicit_end) and (e < total)
    result: dict[str, Any] = {
        "content": numbered,
        "view_start": s,
        "view_end": e,
        "total_lines": total,
        "truncated": truncated,
        "next_cursor": (e + 1) if truncated else None,
    }
    if truncated:
        remaining = total - e
        result["hint"] = (
            f"Showing lines {s}-{e} of {total}. {remaining} more line(s) remain. "
            f"Call read_file again to advance, or pass explicit start_line/end_line "
            f"to jump."
        )
    return result


T = TypeVar("T")


def cap_entries(
    entries: Iterable[T],
    *,
    max_n: int = DEFAULT_LIST_CAP,
    label: str = "entries",
) -> dict[str, Any]:
    """Cap an iterable of entries and return a structured envelope.

    Returns ``{items, truncated, total, hint}``. ``hint`` is only present when
    truncated and tells the agent how to narrow the query.
    """
    materialised = list(entries)
    total = len(materialised)
    if total <= max_n:
        return {"items": materialised, "truncated": False, "total": total}
    return {
        "items": materialised[:max_n],
        "truncated": True,
        "total": total,
        "hint": (
            f"Truncated to first {max_n} {label} of {total}. "
            f"Narrow your query (more specific path, glob, or filter) to see the rest."
        ),
    }


# ---------------------------------------------------------------------------
# View cursor — per-run state stashed on RunContext.metadata
# ---------------------------------------------------------------------------

_CURSOR_KEY = "view_cursors"


def get_view_cursor(run_context: Any | None, path: str) -> int | None:
    """Return the next line to read for *path* in the current run, or None."""
    if run_context is None:
        return None
    cursors = run_context.metadata.get(_CURSOR_KEY)
    if not isinstance(cursors, dict):
        return None
    val = cursors.get(path)
    return int(val) if isinstance(val, int) else None


def set_view_cursor(run_context: Any | None, path: str, next_line: int | None) -> None:
    """Set or clear the next-line cursor for *path*. No-op without a run_context."""
    if run_context is None:
        return
    cursors = run_context.metadata.setdefault(_CURSOR_KEY, {})
    if not isinstance(cursors, dict):
        cursors = {}
        run_context.metadata[_CURSOR_KEY] = cursors
    if next_line is None:
        cursors.pop(path, None)
    else:
        cursors[path] = int(next_line)
