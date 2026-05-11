#!/usr/bin/env python3
"""Stop hook: log session end to SecondBrain event log.

Reads the Claude Code stop payload from stdin and appends a lightweight
session-end event so the episodic memory has a timestamp and stop reason.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}

    stop_reason = payload.get("stop_reason", "unknown")
    session_id = payload.get("session_id", "")

    try:
        sys.path.insert(0, str(REPO_ROOT))
        from brain.cli._factory import get_event_log
        from brain.runtime.service_factory import ensure_runtime_initialized

        ensure_runtime_initialized()
        log = get_event_log()
        log.log_event(
            event_type="session_end",
            actor="claude_code",
            session_id=session_id or None,
            metadata={
                "stop_reason": stop_reason,
                "source": "claude_code_hook",
            },
        )
    except Exception:
        pass  # never block the session from ending

    print(json.dumps({"suppressOutput": True}))


if __name__ == "__main__":
    main()
