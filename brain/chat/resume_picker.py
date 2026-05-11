"""Interactive session-resume picker for ``sb chat --resume-pick``.

Displays a filterable table of recent sessions and returns the chosen
session ID.  Falls back to a plain numbered list when prompt_toolkit is
unavailable or stdin is not a TTY.

Usage::

    session_id = pick_session(session_store, console)
    if session_id:
        # resume it
        ...
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rich.console import Console

    from brain.chat.session_store import SessionStore

try:
    from prompt_toolkit.styles import Style

    _HAS_PT = True
except ImportError:  # pragma: no cover
    _HAS_PT = False


_PICKER_STYLE = None
if _HAS_PT:
    _PICKER_STYLE = Style.from_dict(
        {
            "": "",
            "header": "bold cyan",
            "dim": "ansigray",
            "selected": "bg:ansicyan ansiblack bold",
        }
    )


def pick_session(
    session_store: "SessionStore",
    console: "Console",
    limit: int = 20,
) -> str | None:
    """Show an interactive picker and return the selected session ID.

    Returns ``None`` when the user cancels or no sessions exist.
    """
    try:
        sessions = session_store.list_session_overviews(limit=limit, max_chars=100)
    except Exception as exc:
        console.print(f"[red]Could not list sessions:[/red] {exc}")
        return None

    if not sessions:
        console.print("[dim]No previous sessions found.[/dim]")
        return None

    if _HAS_PT and sys.stdin.isatty():
        return _interactive_pick(sessions, console)
    return _plain_pick(sessions, console)


def _format_row(idx: int, s: object, width: int = 80) -> str:
    """Return a formatted one-line session summary."""
    meta = getattr(s, "metadata", s)
    sid = getattr(meta, "session_id", "?")[:20]
    provider = getattr(meta, "provider", "") or ""
    model = getattr(meta, "model", "") or ""
    title = getattr(meta, "title", "") or ""
    # last message preview
    preview = getattr(s, "last_message_preview", "") or title or ""
    preview = preview[:50].replace("\n", " ")
    prov_model = f"{provider}/{model}" if provider else model
    left = f"  {idx:2d}. [{sid}] {prov_model}"
    right = preview
    gap = max(1, width - len(left) - len(right))
    return left + " " * gap + right


def _plain_pick(sessions: list, console: "Console") -> str | None:
    """Fallback plain-numbered list for non-TTY environments."""
    console.print("[bold cyan]Recent sessions:[/bold cyan]")
    for i, s in enumerate(sessions, 1):
        console.print(_format_row(i, s))
    console.print()
    try:
        raw = input("Enter number (or blank to cancel): ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not raw:
        return None
    try:
        idx = int(raw) - 1
        meta = getattr(sessions[idx], "metadata", sessions[idx])
        return getattr(meta, "session_id", None)
    except (ValueError, IndexError):
        console.print("[red]Invalid selection.[/red]")
        return None


def _interactive_pick(sessions: list, console: "Console") -> str | None:
    """prompt_toolkit-powered fuzzy picker."""
    from prompt_toolkit import prompt as _pt_prompt
    from prompt_toolkit.completion import Completer, Completion

    rows = []
    for i, s in enumerate(sessions, 1):
        meta = getattr(s, "metadata", s)
        sid = getattr(meta, "session_id", "") or ""
        provider = getattr(meta, "provider", "") or ""
        model = getattr(meta, "model", "") or ""
        title = getattr(meta, "title", "") or ""
        preview = getattr(s, "last_message_preview", "") or title or ""
        rows.append(
            {
                "index": i,
                "sid": sid,
                "provider": provider,
                "model": model,
                "preview": preview[:60],
                "label": f"{i}. [{sid[:16]}] {provider}/{model} — {preview[:40]}",
            }
        )

    # Display the table via Rich
    from rich.table import Table

    table = Table(title="Recent Sessions", show_lines=False, box=None)
    table.add_column("#", style="cyan", width=3)
    table.add_column("Session ID", style="dim", width=18)
    table.add_column("Provider/Model", width=22)
    table.add_column("Preview", width=48)
    for r in rows:
        pm = f"{r['provider']}/{r['model']}" if r["provider"] else r["model"]
        table.add_row(str(r["index"]), r["sid"][:16], pm[:22], r["preview"][:48])
    console.print(table)
    console.print(
        "[dim]Type a number to select, or start typing to fuzzy-filter. Blank = cancel.[/dim]"
    )

    class _SessionCompleter(Completer):
        def get_completions(self, document, complete_event):
            text = document.text_before_cursor.lower()
            for r in rows:
                label = r["label"].lower()
                if text in label or text in r["sid"].lower():
                    yield Completion(
                        str(r["index"]),
                        start_position=-len(document.text_before_cursor),
                        display=r["label"],
                    )

    try:
        raw = _pt_prompt(
            "session> ",
            completer=_SessionCompleter(),
            complete_while_typing=True,
        ).strip()
    except (EOFError, KeyboardInterrupt):
        return None

    if not raw:
        return None

    # Accept plain number OR partial session-id
    if raw.isdigit():
        idx = int(raw) - 1
        if 0 <= idx < len(rows):
            return rows[idx]["sid"]
    else:
        # Fuzzy match against sid and preview
        for r in rows:
            if raw.lower() in r["sid"].lower() or raw.lower() in r["preview"].lower():
                return r["sid"]

    console.print(f"[red]No session matched '{raw}'.[/red]")
    return None
