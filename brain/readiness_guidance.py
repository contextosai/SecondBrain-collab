"""Shared user-facing guidance for sparse or missing local knowledge state."""

from __future__ import annotations


def promoted_knowledge_guidance() -> str:
    return (
        "Use `sb capture ...` for quick context, or run `sb ingest vault/` "
        "to build promoted knowledge from an existing vault."
    )


def offline_index_guidance() -> str:
    return "Optional: run `sb context index` for the offline context index."


def no_context_guidance() -> str:
    return f"{promoted_knowledge_guidance()} {offline_index_guidance()}"
