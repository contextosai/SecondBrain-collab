#!/usr/bin/env python3
"""PostToolUse hook: auto-ingest vault .md files when Claude edits them.

Reads the Claude Code hook JSON payload from stdin and queues an
incremental ingest if the edited file lives under vault/.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
VAULT_DIR = REPO_ROOT / "vault"
PYTHON = REPO_ROOT / ".venv" / "bin" / "python"


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    tool_input: dict = payload.get("tool_input") or {}
    file_path_str: str = tool_input.get("file_path", "")
    if not file_path_str:
        sys.exit(0)

    file_path = Path(file_path_str)
    if not file_path.suffix == ".md":
        sys.exit(0)

    try:
        rel = file_path.resolve().relative_to(VAULT_DIR.resolve())
    except ValueError:
        sys.exit(0)

    # Fire-and-forget incremental ingest
    subprocess.Popen(
        [str(PYTHON), "-m", "brain.cli", "ingest", str(file_path)],
        cwd=str(REPO_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    print(
        json.dumps(
            {
                "suppressOutput": True,
                "systemMessage": f"Auto-ingesting vault file: {rel}",
            }
        )
    )


if __name__ == "__main__":
    main()
