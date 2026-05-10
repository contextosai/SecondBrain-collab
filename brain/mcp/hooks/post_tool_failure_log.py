#!/usr/bin/env python3
"""PostToolUseFailure hook: append failed Bash commands to a JSONL log.

Useful for spotting recurring breakages (test flakes, import errors, missing
binaries). Writes to vault/00_inbox/_tool_failures.jsonl so failures show up
in the next ingest sweep.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
LOG_PATH = REPO_ROOT / "vault" / "00_inbox" / "_tool_failures.jsonl"
MAX_STDERR = 400


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    if payload.get("tool_name") != "Bash":
        sys.exit(0)

    tool_input = payload.get("tool_input") or {}
    tool_response = payload.get("tool_response") or {}
    command = tool_input.get("command", "")
    if not command:
        sys.exit(0)

    stderr = (tool_response.get("stderr") or tool_response.get("error") or "")[-MAX_STDERR:]
    exit_code = tool_response.get("exit_code") or tool_response.get("returncode")

    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": payload.get("session_id", ""),
        "command": command[:500],
        "exit_code": exit_code,
        "stderr_tail": stderr,
    }

    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a") as f:
            f.write(json.dumps(record) + "\n")
    except Exception:
        pass

    sys.exit(0)


if __name__ == "__main__":
    main()
