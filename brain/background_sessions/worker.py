"""Worker entry point for detached background sessions."""

from __future__ import annotations

import sys

from .runtime import run_background_session_once


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    if not argv:
        print("usage: python -m brain.background_sessions.worker <session_id>", file=sys.stderr)
        return 2
    run_background_session_once(argv[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
