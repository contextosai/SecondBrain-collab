#!/usr/bin/env python3
"""Verify that all optional stack services are reachable."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from brain.integrations.health import stack_status_snapshot

repo_root = Path(__file__).resolve().parent.parent
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

try:
    from dotenv import load_dotenv

    for env_file in (repo_root / ".env", repo_root / ".env.local"):
        if env_file.is_file():
            load_dotenv(env_file, override=False)
except ImportError:
    pass


def main() -> int:
    payload = stack_status_snapshot()
    if "--json" in sys.argv:
        print(json.dumps(payload, indent=2))
        return 0 if payload["ok"] else 1

    print("SecondBrain Stack Health")
    print("========================")
    for name, status in payload["services"].items():
        enabled = status.get("enabled", True)
        state = "DISABLED" if not enabled else ("OK" if status["health_reachable"] else "FAIL")
        print(f"{name:<8} {state:<8} mode={status.get('mode', 'n/a')} {status['message']}")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
