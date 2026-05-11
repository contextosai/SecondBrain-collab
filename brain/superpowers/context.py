"""Shared vault-context assembly for external bridge sessions."""

from __future__ import annotations

from brain.superpowers.workspace_context import render_block as _render_workspace_block

_CONTEXT_TOP_K = 8
_MAX_CONTEXT_CHARS = 12_000


def build_superpowers_context(
    topic: str,
    top_k: int = _CONTEXT_TOP_K,
    *,
    include_workspace_context: bool = True,
    max_chars: int = _MAX_CONTEXT_CHARS,
) -> str:
    """Pull relevant vault facts for *topic* and return a context preamble.

    A standing workspace-context block (``<vault>/_workspace_context.md``) is
    prepended by default when present so team-wide defaults are visible to every
    agent, regardless of what ``topic`` retrieved.
    """
    workspace_block = _render_workspace_block() if include_workspace_context else ""

    try:
        from brain.cli._factory import get_retriever
        from brain.config import get_settings
        from brain.context_packs.service import ContextPackService
        from brain.state import EventLog

        settings = get_settings()
        retriever = get_retriever()
        pack = ContextPackService(
            db_path=settings.paths.db_path,
            state_dir=settings.paths.state_dir,
            vault_path=settings.paths.vault,
            retriever=retriever,
            event_log=EventLog(settings.paths.db_path),
        ).build(topic, top_k=top_k, persist=False, include_plan=False)

        if not pack.relevant_facts and not pack.durable_facts:
            # If retrieval is empty but a workspace block exists, still
            # return the block so the agent has standing context.
            return workspace_block[:max_chars] if workspace_block else ""

        lines = []
        if workspace_block:
            lines.append(workspace_block)
        lines.append("# SecondBrain Knowledge Context")
        for fact in pack.durable_facts[:top_k]:
            lines.append(f"\n## {fact.category}:{fact.memory_id}")
            lines.append(fact.text[:800])
        for fact in pack.evidence[: max(0, top_k - len(pack.durable_facts))]:
            lines.append(f"\n## {fact.anchor or fact.path}")
            lines.append(fact.text[:800])

        if pack.prior_decisions:
            lines.append("\n## Prior Decisions")
            for d in pack.prior_decisions[:3]:
                lines.append(f"- {d.title}: {d.rationale}" if d.rationale else f"- {d.title}")

        if pack.open_loops:
            lines.append("\n## Open Loops")
            for loop in pack.open_loops[:3]:
                lines.append(f"- {loop}")

        raw = "\n".join(lines)
        return raw[:max_chars]

    except Exception:
        return workspace_block[:max_chars] if workspace_block else ""
