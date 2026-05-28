#!/usr/bin/env python3
"""UserPromptSubmit hook: append a small audit row when the user submits a prompt.

Reads the Claude Code prompt-submit payload from stdin and appends one
JSON line to ``~/.secondbrain/logs/prompt_submit.jsonl``. The hook is
opt-in: set ``SB_HOOK_PROMPT_LOG=0`` to disable (default on). Each line
holds the ts, session_id, agent_name (when supplied), prompt length,
and a SHA-256 of the prompt — the full prompt body is NOT logged so
sensitive content doesn't leak into a plaintext audit file.

The hook never blocks: any write failure is silently swallowed so a
permission/disk issue can't gate the user's prompt.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

_LOG_PATH = Path.home() / ".secondbrain" / "logs" / "prompt_submit.jsonl"
_MAX_PROMPT_LEN_FOR_HASH = 1_000_000  # 1 MB cap; longer prompts get a truncated hash.


def _flag_enabled(name: str, *, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def main() -> None:
    if not _flag_enabled("SB_HOOK_PROMPT_LOG"):
        sys.exit(0)

    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}

    prompt = str(payload.get("prompt") or payload.get("input") or "")
    session_id = str(payload.get("session_id") or "")
    agent_name = str(payload.get("agent_name") or payload.get("agent") or "")

    truncated = prompt[:_MAX_PROMPT_LEN_FOR_HASH]
    sha = hashlib.sha256(truncated.encode("utf-8")).hexdigest() if truncated else ""

    row = {
        "ts": _now_iso(),
        "event": "user_prompt_submit",
        "session_id": session_id,
        "agent_name": agent_name,
        "prompt_len": len(prompt),
        "prompt_sha256": sha,
    }

    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass  # never block on a logging failure

    sys.exit(0)


if __name__ == "__main__":
    main()
