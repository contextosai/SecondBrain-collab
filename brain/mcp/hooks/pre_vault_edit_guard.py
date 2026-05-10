#!/usr/bin/env python3
"""PreToolUse hook: deny Edit/Write to vault/ paths that don't fit the schema.

Allows top-level dirs that already exist (e.g. 00_inbox, 01_projects, wiki)
or match the conventional prefix patterns (NN_*, _*). Loose .md files at
vault/ root are allowed (USER.md, HABITS.md style). Anything else is denied
with a clear hint about valid locations.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
VAULT_DIR = REPO_ROOT / "vault"
CONVENTION = re.compile(r"^(?:\d{2}_\w+|_\w+)$")


def _existing_top_dirs() -> set[str]:
    if not VAULT_DIR.exists():
        return set()
    return {p.name for p in VAULT_DIR.iterdir() if p.is_dir()}


def _allow() -> None:
    sys.exit(0)


def _deny(reason: str) -> None:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        )
    )
    sys.exit(0)


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        _allow()

    tool_input = payload.get("tool_input") or {}
    file_path_str = tool_input.get("file_path", "")
    if not file_path_str:
        _allow()

    try:
        file_path = Path(file_path_str).resolve()
        rel = file_path.relative_to(VAULT_DIR.resolve())
    except (ValueError, OSError):
        _allow()

    parts = rel.parts
    if not parts:
        _allow()

    first = parts[0]

    # Loose file at vault root (e.g., USER.md, HABITS.md)
    if len(parts) == 1 and first.endswith(".md"):
        _allow()

    existing = _existing_top_dirs()
    if first in existing or CONVENTION.match(first):
        _allow()

    valid = sorted(existing) or ["00_inbox", "01_projects", "03_decisions"]
    _deny(
        f"vault/{first}/ does not match the SecondBrain vault schema. "
        f"Valid top-level dirs: {', '.join(valid)}. "
        "If this is an intentional new section, create it manually first "
        "or use a name like NN_topic or _topic."
    )


if __name__ == "__main__":
    main()
