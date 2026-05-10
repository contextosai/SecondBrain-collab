"""Adapter capability template."""

from __future__ import annotations


def run_capability(args: dict) -> dict:
    query = str(args.get("query", "")).strip()
    if not query:
        return {"error": "query required"}
    return {"ok": True, "query": query}
