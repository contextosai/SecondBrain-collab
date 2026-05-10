"""Input resolution helpers for CLI commands.

Allows string arguments to reference file paths or stdin:

    @/path/to/file   — read the file and use its contents
    @@               — literal "@" (escape)
    -                — read from stdin (at most one flag per invocation)

Designed for agent-driven workflows where large inputs (meeting transcripts,
long questions, JSON blobs) are passed via files rather than shell arguments.
"""

from __future__ import annotations

import sys
from pathlib import Path


class InputResolutionError(Exception):
    """Raised when @file input cannot be resolved."""


_STDIN_CONSUMED = False  # module-level guard — reset between tests


def _reset_stdin_guard() -> None:
    global _STDIN_CONSUMED
    _STDIN_CONSUMED = False


def resolve_input(value: str, *, allow_stdin: bool = True) -> str:
    """Resolve a CLI string argument that may reference a file or stdin.

    Rules
    -----
    ``@@``              → literal ``@``
    ``@/path``          → contents of that file (UTF-8, trailing whitespace stripped)
    ``@path``           → same (absolute or relative)
    ``-``               → contents of stdin (consumed once per process)
    anything else       → returned as-is
    """
    global _STDIN_CONSUMED

    if value == "@@":
        return "@"

    if value == "-":
        if not allow_stdin:
            raise InputResolutionError("stdin (-) is not allowed for this argument")
        if _STDIN_CONSUMED:
            raise InputResolutionError(
                "stdin can only be consumed once; use @file for subsequent arguments"
            )
        _STDIN_CONSUMED = True
        return sys.stdin.read()

    if value.startswith("@"):
        raw_path = value[1:]
        if not raw_path:
            raise InputResolutionError("@ must be followed by a file path (e.g. @/tmp/text.md)")
        path = Path(raw_path).expanduser()
        if not path.exists():
            raise InputResolutionError(f"@file not found: {path}")
        if not path.is_file():
            raise InputResolutionError(f"@file is not a regular file: {path}")
        try:
            return path.read_text(encoding="utf-8").rstrip()
        except OSError as exc:
            raise InputResolutionError(f"cannot read @file {path}: {exc}") from exc

    return value
