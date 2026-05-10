"""Output mode helpers: TTY detection and console construction."""

from __future__ import annotations

import sys

from rich.console import Console


def is_pipe() -> bool:
    """Return True when stdout is not a TTY (piped or redirected)."""
    return not sys.stdout.isatty()


def make_console(
    *,
    json_mode: bool = False,
    quiet: bool = False,
) -> Console:
    """Build a Rich Console appropriate for the current output mode.

    * *json_mode* — no markup, no emoji, force_terminal=False
    * *quiet*     — suppress non-essential output (still allows errors)
    * piped       — auto-detected; disables colour escape codes
    """
    if json_mode:
        return Console(
            highlight=False,
            markup=False,
            emoji=False,
            force_terminal=False,
            no_color=True,
        )
    if is_pipe():
        return Console(
            force_terminal=False,
            no_color=True,
        )
    if quiet:
        return Console(quiet=True)
    return Console()
