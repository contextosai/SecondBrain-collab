#!/usr/bin/env python3
"""SessionStart hook: inject SecondBrain context at the start of each session.

Outputs a brief systemMessage with vault stats, available MCP tools, a small
bounded memory snapshot, the top open loops, and a recall preview that
shows what memory has on the highest-priority open loop.

Toggle individual sections via env flags (set to "0" to disable):
  SB_HOOK_MEMORY      — pinned & static memory snapshot
  SB_HOOK_OPEN_LOOPS  — open-loop preview (also disables recall preview)
  SB_HOOK_RECALL      — recall preview keyed off the top open loop
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
VAULT_DIR = REPO_ROOT / "vault"

# Hard caps. The hook runs synchronously with a 10s timeout; small budgets
# keep startup fast and prevent the system message from dominating context.
_MEMORY_LINE_BUDGET = 12
_MEMORY_CHAR_BUDGET = 1600
_OPEN_LOOPS_PREVIEW = 3
_RECALL_PREVIEW_HITS = 2
_RECALL_QUERY_MAX_CHARS = 120


def _flag_enabled(name: str, *, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _vault_stats() -> dict:
    try:
        md_files = list(VAULT_DIR.rglob("*.md")) if VAULT_DIR.exists() else []
        return {"md_files": len(md_files)}
    except Exception:
        return {"md_files": 0}


def _open_store() -> Any | None:
    """Best-effort MemoryStore handle. Returns None on any failure."""
    try:
        from brain.config import get_settings
        from brain.memory import MemoryStore
    except Exception:
        return None
    try:
        settings = get_settings()
        return MemoryStore(settings.paths.db_path)
    except Exception:
        return None


def _memory_snapshot(store: Any) -> tuple[list[str], int]:
    """Return ([formatted lines], total active count).

    Pulls only pinned-or-static active long-term memories via the operator
    filter syntax. Heavy paths (semantic index, retriever, embeddings) are
    intentionally avoided — this is a fast read, not a search.
    """
    if store is None:
        return [], 0
    try:
        rows = store.ltm_list(
            status="active",
            sort="importance",
            limit=_MEMORY_LINE_BUDGET,
            filter={"OR": [{"pinned": True}, {"is_static": True}]},
        )
    except Exception:
        return [], 0

    lines: list[str] = []
    used = 0
    for mem in rows:
        marker = "📌" if mem.pinned else "•"
        text = mem.content.strip().replace("\n", " ")
        line = f"  {marker} [{mem.category}] {text}"
        if used + len(line) > _MEMORY_CHAR_BUDGET:
            break
        lines.append(line)
        used += len(line)

    try:
        total_active = len(store.ltm_list(status="active", limit=10000))
    except Exception:
        total_active = len(rows)

    return lines, total_active


def _open_loops() -> list[dict]:
    """Return open-loop rows sorted by priority. Empty list on any failure."""
    try:
        from brain.open_loops import scan_open_loops
    except Exception:
        return []
    if not VAULT_DIR.exists():
        return []
    try:
        items = scan_open_loops(VAULT_DIR, limit=50)
    except Exception:
        return []
    items.sort(key=lambda row: int(row.get("priority_score") or 0), reverse=True)
    return items


def _format_open_loops(items: list[dict]) -> list[str]:
    return [
        f"  ◦ [{row['kind']}] {str(row.get('text', '')).strip()[:120]} "
        f"({row.get('path', '?')}:{row.get('line', '?')})"
        for row in items[:_OPEN_LOOPS_PREVIEW]
    ]


def _recall_preview(store: Any, anchor: dict | None) -> list[str]:
    """FTS lookup against memory using the anchor open-loop's text as the query.

    Uses ltm_search_fts directly — no embedding load, no semantic index init.
    Returns up to _RECALL_PREVIEW_HITS lines.
    """
    if store is None or not anchor:
        return []
    query = str(anchor.get("text") or "").strip()
    if not query:
        return []
    query = query[:_RECALL_QUERY_MAX_CHARS]

    try:
        results = store.ltm_search_fts(query, top_k=_RECALL_PREVIEW_HITS, status="active")
    except Exception:
        return []
    if not results:
        return []
    return [
        f"  ↳ [{r.category}] {r.content.strip().replace(chr(10), ' ')[:140]}"
        for r in results[:_RECALL_PREVIEW_HITS]
    ]


def main() -> None:
    try:
        json.load(sys.stdin)
    except Exception:
        pass

    show_memory = _flag_enabled("SB_HOOK_MEMORY")
    show_open_loops = _flag_enabled("SB_HOOK_OPEN_LOOPS")
    show_recall = _flag_enabled("SB_HOOK_RECALL") and show_open_loops and show_memory

    stats = _vault_stats()
    store = _open_store() if (show_memory or show_recall) else None

    memory_lines: list[str] = []
    memory_total = 0
    if show_memory:
        memory_lines, memory_total = _memory_snapshot(store)

    open_loop_items: list[dict] = []
    open_loop_lines: list[str] = []
    if show_open_loops:
        open_loop_items = _open_loops()
        open_loop_lines = _format_open_loops(open_loop_items)

    recall_lines: list[str] = []
    recall_anchor: dict | None = None
    if show_recall and open_loop_items:
        recall_anchor = open_loop_items[0]
        recall_lines = _recall_preview(store, recall_anchor)

    mcp_tools = [
        "secondbrain_recall(query, top_k=8)  — hybrid vault search",
        "secondbrain_ask(question)            — DataAgent synthesis",
        "secondbrain_ingest(path)             — ingest file into vault",
        "secondbrain_pack(intent)             — generate context pack",
        "secondbrain_shravan_add(content)     — source-aware intake",
        "secondbrain_manan_reflect(id)        — reflect on intake",
        "secondbrain_nididhyasan_implement(id) — convert reflection to practice",
        "secondbrain_knowledge_status()       — knowledge maturity status",
        "secondbrain_knowledge_review()       — review pending assimilation",
        "secondbrain_open_loops()             — list TODO/OPENLOOP items",
        "secondbrain_decision_extract(text)   — extract decisions",
        "secondbrain_meeting_extract(transcript, title) — meeting copilot",
        "secondbrain_grounded_answer(question) — evidence-chain QA",
        "secondbrain_memory_feedback(memory_id|query, helpful) — rate a memory's usefulness",  # noqa: E501
    ]

    header_bits: list[str] = [f"Vault: {stats['md_files']} markdown files"]
    if show_memory:
        header_bits.append(f"memory: {memory_total} active LTMs")
    if show_open_loops and len(open_loop_items) > 0:
        header_bits.append(f"open loops: {len(open_loop_items)}")

    parts: list[str] = [f"SecondBrain is active. {'; '.join(header_bits)}."]

    if memory_lines:
        parts.append("")
        parts.append(
            "Memory — pinned & core facts (call secondbrain_recall for query-specific lookups):"
        )
        parts.extend(memory_lines)

    if open_loop_lines:
        parts.append("")
        parts.append(f"Open loops (top {len(open_loop_lines)} of {len(open_loop_items)}):")
        parts.extend(open_loop_lines)

    if recall_lines and recall_anchor is not None:
        anchor_text = str(recall_anchor.get("text") or "").strip()[:80]
        parts.append("")
        parts.append(f'Memory hits for top open loop ("{anchor_text}"):')
        parts.extend(recall_lines)

    parts.append("")
    parts.append("Available MCP tools (server: secondbrain):")
    parts.extend(f"  • {t}" for t in mcp_tools)
    parts.append("CLI: run `sb <cmd>` via Bash, or call MCP tools directly.")

    print(json.dumps({"systemMessage": "\n".join(parts)}))


if __name__ == "__main__":
    main()
