"""Bridge :class:`SessionProtocol` items into the existing compaction layer.

The kernel's :mod:`brain.kernel.compaction` module operates on
``ChatMessage``-shaped dicts (``{"role": str, "content": str, ...}``)
produced by the chat runtime. Sessions, however, store opaque
``Mapping[str, Any]`` items. This adapter sits between them so a
runtime that uses a :class:`SessionProtocol` can compact its history
without re-implementing the strategies.

Two compaction directions are useful:

1. **Read-time compaction** — ``compact_session_for_call(session,
   strategy)`` fetches the items, runs them through ``strategy.compact``,
   and returns the trimmed message list (the original session is
   untouched).
2. **In-place rewrite** — ``rewrite_session_in_place(session, strategy)``
   does the same and then clears + repopulates the session with the
   compacted items so subsequent reads stay small. Use this sparingly
   — it loses the full transcript.

A small :func:`session_items_to_messages` helper coerces the dict
items into ``ChatMessage``-style dicts the compactor accepts.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import logging

from brain.kernel.compaction import CompactionDecision, CompactStrategy, decision_to_item
from brain.kernel.event_envelope import EnvelopedItem, make_envelope
from brain.kernel.hook_registry import HookRegistry, get_hook_registry
from brain.kernel.hooks import (
    HookEvent,
    PostCompactPayload,
    PreCompactPayload,
)
from brain.kernel.policies import ChatMessage
from brain.kernel.session import SessionProtocol

__all__ = [
    "compact_session_for_call",
    "rewrite_session_in_place",
    "session_items_to_messages",
]

_LOG = logging.getLogger(__name__)


def session_items_to_messages(items: list[Mapping[str, Any]]) -> list[ChatMessage]:
    """Coerce session items into ``ChatMessage``-shaped dicts.

    Each item must have a ``role`` (rejected otherwise — :class:`Session`
    enforces this on ``add_items`` but adapter inputs can be looser).
    Unknown fields pass through unchanged so the compactor's tool-pair
    matcher can still see ``tool_call_id`` etc.
    """
    out: list[ChatMessage] = []
    for it in items:
        if "role" not in it:
            raise ValueError(f"session item missing 'role': {it!r}")
        out.append(dict(it))  # type: ignore[arg-type]
    return out


async def compact_session_for_call(
    session: SessionProtocol,
    strategy: CompactStrategy,
    *,
    limit: int | None = None,
) -> CompactionDecision:
    """Fetch + compact session history without mutating the session.

    Pass ``limit`` to read only the last N items first — useful if the
    session is huge and the strategy will tail-window anyway.
    """
    raw_items = await session.get_items(limit=limit)
    messages = session_items_to_messages(list(raw_items))
    return strategy.compact(messages)


async def rewrite_session_in_place(
    session: SessionProtocol,
    strategy: CompactStrategy,
    *,
    limit: int | None = None,
    run_id: str = "",
    trace_id: str | None = None,
    agent_name: str = "framework",
    reason: str = "context_overflow",
    hook_registry: HookRegistry | None = None,
    fire_hooks: bool = True,
) -> CompactionDecision:
    """Compact + persist back: clear and repopulate the session.

    Returns the same :class:`CompactionDecision` produced during the
    read-only pass. Caller can inspect ``decision.summary_text`` etc.
    before deciding whether to keep the rewrite.

    The session is cleared *before* re-adding the new items, so this
    operation is destructive — the original transcript cannot be
    recovered from this session afterwards.

    Wave 2: when the session supports ``add_enveloped`` we also emit
    a typed :class:`brain.kernel.items.CompactionItem` with
    ``source="compaction"`` so a replay can reconstruct *what
    happened*, even after the original items are gone. The
    ``original_range`` is computed from the seq window we observed
    just before clearing — for sessions without seq tracking we fall
    back to ``(1, len(messages))`` so the audit row still anchors a
    sensible range.
    """
    decision = await compact_session_for_call(session, strategy, limit=limit)

    # Snapshot the seq window before we destroy it so the CompactionItem
    # can name the range it just collapsed. ``get_items_with_seq`` is
    # the first-party seq accessor; sessions without it fall back to a
    # ``(1, len(decision.messages))`` placeholder.
    original_range: tuple[int, int] = (1, max(1, len(decision.messages)))
    get_with_seq = getattr(session, "get_items_with_seq", None)
    if callable(get_with_seq):
        try:
            pairs = await get_with_seq()
            if pairs:
                original_range = (int(pairs[0][0]), int(pairs[-1][0]))
        except Exception:  # noqa: BLE001 — best-effort audit metadata
            _LOG.debug("rewrite_session_in_place: get_items_with_seq failed", exc_info=True)

    # Wave 3C: fire PRE_COMPACT *before* clearing so subscribers see the
    # actual seq range that's about to vanish. Dispatch is fail-soft —
    # a misbehaving hook can't block the rewrite. abort signals are
    # respected: if any pre-compact hook returns FAILED_ABORT we return
    # the read-only decision without persisting the rewrite. The
    # session is still intact at this point.
    if fire_hooks:
        registry = hook_registry or get_hook_registry()
        pre_payload = PreCompactPayload(
            event=HookEvent.PRE_COMPACT,
            run_id=run_id,
            agent_name=agent_name,
            reason=reason,
            seq_start=original_range[0],
            seq_end=original_range[1],
            tokens_before=decision.tokens_before,
        )
        try:
            pre_outcomes = await registry.dispatch(HookEvent.PRE_COMPACT, pre_payload)
        except Exception:  # noqa: BLE001 — dispatch should not raise
            pre_outcomes = []
            _LOG.debug("rewrite_session_in_place: pre_compact dispatch raised", exc_info=True)
        if any(o.should_abort for o in pre_outcomes):
            _LOG.info(
                "rewrite_session_in_place: aborted by pre_compact hook (seq=%s..%s, hooks=%d)",
                original_range[0],
                original_range[1],
                len(pre_outcomes),
            )
            return decision

    await session.clear_session()
    if decision.messages:
        await session.add_items([dict(m) for m in decision.messages])

    # Emit the audit row last so a reader sees the new compacted items
    # *before* the synthetic CompactionItem marker — chronologically
    # correct and consistent with how the runner emits at transition
    # points.
    add_enveloped = getattr(session, "add_enveloped", None)
    if callable(add_enveloped):
        item = decision_to_item(decision, original_range=original_range)
        # Seq is owned by the session; we estimate by reading the
        # current max and adding one. This is racy if a parallel
        # writer is active, but the rewrite path is already
        # destructive enough that callers serialise it externally.
        seq = original_range[1] + len(decision.messages) + 1
        if callable(get_with_seq):
            try:
                pairs = await get_with_seq()
                if pairs:
                    seq = int(pairs[-1][0]) + 1
            except Exception:  # noqa: BLE001
                _LOG.debug(
                    "rewrite_session_in_place: post-clear get_items_with_seq failed",
                    exc_info=True,
                )
        env = make_envelope(seq=seq, run_id=run_id, source="compaction", trace_id=trace_id)
        try:
            await add_enveloped([EnvelopedItem(envelope=env, item=item)])
        except Exception:  # noqa: BLE001
            _LOG.debug("rewrite_session_in_place: add_enveloped failed", exc_info=True)

    # Wave 3C: fire POST_COMPACT after persistence completes so
    # subscribers observe the final state (CompactionItem already
    # landed, new compacted history already readable). tokens_after
    # comes from the decision, summary_message from the synthetic.
    if fire_hooks:
        registry = hook_registry or get_hook_registry()
        post_payload = PostCompactPayload(
            event=HookEvent.POST_COMPACT,
            run_id=run_id,
            agent_name=agent_name,
            reason=reason,
            seq_start=original_range[0],
            seq_end=original_range[1],
            tokens_before=decision.tokens_before,
            tokens_after=decision.tokens_after,
            summary_message=decision.summary_text,
        )
        try:
            await registry.dispatch(HookEvent.POST_COMPACT, post_payload)
        except Exception:  # noqa: BLE001 — dispatch should not raise
            _LOG.debug("rewrite_session_in_place: post_compact dispatch raised", exc_info=True)

    return decision
