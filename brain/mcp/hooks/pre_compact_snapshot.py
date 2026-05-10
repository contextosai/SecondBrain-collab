#!/usr/bin/env python3
"""PreCompact hook: snapshot key SecondBrain state before context compaction.

Writes /tmp/sb_pre_compact_<session_id>.json with branch, recent commits,
open-loop count, and decision count. The PostCompact hook reads this back
to give Claude a more useful re-orientation than the static fallback.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
VAULT_DIR = REPO_ROOT / "vault"


def _run(cmd: list[str], timeout: int = 3) -> str:
    try:
        out = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return out.stdout.strip()
    except Exception:
        return ""


def _open_loop_count() -> int:
    if not VAULT_DIR.exists():
        return 0
    try:
        out = subprocess.run(
            ["grep", "-rEc", r"\b(TODO|OPENLOOP|OPEN_LOOP|FIXME)\b", str(VAULT_DIR)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        total = 0
        for line in out.stdout.splitlines():
            _, _, n = line.rpartition(":")
            try:
                total += int(n)
            except ValueError:
                pass
        return total
    except Exception:
        return 0


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}

    session_id = payload.get("session_id", "unknown")

    snapshot = {
        "session_id": session_id,
        "branch": _run(["git", "rev-parse", "--abbrev-ref", "HEAD"]),
        "recent_commits": _run(["git", "log", "--oneline", "-5"]).splitlines(),
        "open_loops": _open_loop_count(),
        "modified_files": _run(["git", "status", "--porcelain"]).splitlines()[:10],
    }

    snap_path = Path(f"/tmp/sb_pre_compact_{session_id}.json")
    try:
        snap_path.write_text(json.dumps(snapshot, indent=2))
    except Exception:
        pass

    # No output needed; PostCompact will read the snapshot
    sys.exit(0)


if __name__ == "__main__":
    main()
