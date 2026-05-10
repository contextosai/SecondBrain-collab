#!/usr/bin/env python3
"""PostCompact hook: re-inject SecondBrain context after context compaction.

After compaction, Claude may lose awareness of the vault and MCP tools.
This hook re-emits the key facts as a systemMessage.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
VAULT_DIR = REPO_ROOT / "vault"


def _vault_stats() -> dict:
    try:
        md_files = list(VAULT_DIR.rglob("*.md")) if VAULT_DIR.exists() else []
        return {"md_files": len(md_files)}
    except Exception:
        return {"md_files": 0}


def _load_snapshot(session_id: str) -> dict:
    snap = Path(f"/tmp/sb_pre_compact_{session_id}.json")
    if not snap.exists():
        return {}
    try:
        return json.loads(snap.read_text())
    except Exception:
        return {}


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}

    session_id = payload.get("session_id", "unknown")
    stats = _vault_stats()
    snap = _load_snapshot(session_id)

    base = (
        "[Context compacted] SecondBrain vault has "
        f"{stats['md_files']} markdown files. "
        "MCP server 'secondbrain' is active with tools: "
        "secondbrain_recall, secondbrain_ask, secondbrain_ingest, secondbrain_pack, "
        "secondbrain_shravan_add, secondbrain_manan_reflect, "
        "secondbrain_nididhyasan_implement, secondbrain_knowledge_status, "
        "secondbrain_knowledge_review, secondbrain_open_loops, secondbrain_decision_extract, "
        "secondbrain_meeting_extract, secondbrain_grounded_answer. "
        "Skills available: /sb-ask /sb-ingest /sb-pack /sb-open-loops "
        "/sb-decision-extract /sb-meeting /sb-weekly-review /sb-grounded /sb-data-agent."
    )

    if snap:
        branch = snap.get("branch") or "?"
        loops = snap.get("open_loops", "?")
        modified = snap.get("modified_files") or []
        commits = snap.get("recent_commits") or []
        ctx_lines = [f"Pre-compact state: branch={branch}, open_loops={loops}."]
        if modified:
            ctx_lines.append(f"Modified files: {', '.join(modified[:5])}")
        if commits:
            ctx_lines.append(f"Recent commits: {commits[0]}")
        base = base + " " + " ".join(ctx_lines)

    print(json.dumps({"systemMessage": base}))


if __name__ == "__main__":
    main()
