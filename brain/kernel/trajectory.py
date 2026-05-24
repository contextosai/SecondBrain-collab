"""Offline trajectory compressor — post-process a completed agent run.

This module is the *offline* counterpart to
:mod:`brain.kernel.compaction`. The compaction module operates
mid-conversation, trimming the prompt before each LLM round-trip. The
trajectory compressor here runs **after a run has finished**: take the
final ordered list of :class:`~brain.kernel.items.RunItem` objects
that the runner produced, protect the load-bearing endpoints, and
collapse the middle into a single synthetic summary item.

Why offline at all?
    * Karma / dreamer / reorganizer all replay completed runs back into
      themselves. Replaying the raw trajectory is wasteful (10k tokens
      to recompute one decision); replaying a compressed trajectory
      keeps the lesson but drops the noise.
    * Long-lived sessions accumulate hundreds of items even after
      live compaction. A scheduled offline sweep keeps the on-disk
      transcript bounded without affecting the live session.
    * Stored trajectories that ever feed back into an LLM should carry
      the kernel's "REFERENCE ONLY" prefix so the resuming model
      treats them as background, not active instructions — exactly
      what :func:`brain.kernel.compaction.format_structured_summary`
      already produces.

What we protect verbatim:

* The first system / user message (the original prompt context — the
  thing the run was *for*).
* The last ``keep_recent_turns`` *paired* turns, where a "turn" is one
  user/assistant exchange plus any tool calls and their outputs. We
  count from the end and stop on a clean turn boundary so a
  :class:`~brain.kernel.items.ToolCallItem` is never separated from
  its :class:`~brain.kernel.items.ToolOutputItem`.

Everything in between is rendered as plain text, fed to the injected
:class:`~brain.kernel.compaction.Summarizer`, and replaced with a
single synthetic :class:`~brain.kernel.items.MessageItem` carrying the
structured-summary wrapping. On summariser failure we degrade
gracefully: the middle is dropped and a placeholder note is emitted
instead — never raise out of compression, the caller asked for a
best-effort transcript.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Iterable

from brain.kernel.compaction import Summarizer, format_structured_summary
from brain.kernel.items import (
    MessageItem,
    RunItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)

logger = logging.getLogger(__name__)


__all__ = [
    "CompressedTrajectory",
    "TrajectoryCompressor",
    "items_to_plain_text",
]


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class CompressedTrajectory:
    """Outcome of :meth:`TrajectoryCompressor.compress`."""

    items: list[RunItem]
    items_before: int
    items_after: int
    summary_text: str = ""
    """Empty when the trajectory was below the threshold or the
    summariser failed."""
    notes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.items_after < self.items_before


# ---------------------------------------------------------------------------
# Compressor
# ---------------------------------------------------------------------------


class TrajectoryCompressor:
    """Collapse the middle of a completed trajectory into one summary item.

    Construct with a :class:`~brain.kernel.compaction.Summarizer`
    instance (typically wrapping a cheap LLM provider — the same one
    used for live compaction is a fine default). Call :meth:`compress`
    on any list of :class:`~brain.kernel.items.RunItem` objects.

    Threading: stateless after construction — safe to share across
    threads as long as the underlying summariser is.
    """

    def __init__(
        self,
        summarizer: Summarizer,
        *,
        keep_recent_turns: int = 4,
        min_items_to_compress: int = 8,
        summary_agent_name: str = "system",
    ) -> None:
        if keep_recent_turns < 1:
            raise ValueError("keep_recent_turns must be >= 1")
        if min_items_to_compress < 1:
            raise ValueError("min_items_to_compress must be >= 1")
        self._summarizer = summarizer
        self._keep_recent = int(keep_recent_turns)
        self._min_items = int(min_items_to_compress)
        self._summary_agent = summary_agent_name

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def compress(self, items: Iterable[RunItem]) -> CompressedTrajectory:
        """Return a compressed copy of *items*.

        Original input is never mutated. When the trajectory is below
        ``min_items_to_compress`` or contains nothing in the middle to
        compress, the input is echoed back verbatim with ``changed=False``.
        """

        items_list = list(items)
        before = len(items_list)

        if before < self._min_items:
            return CompressedTrajectory(
                items=list(items_list),
                items_before=before,
                items_after=before,
                notes=["below_threshold"],
            )

        head_idx = self._head_protect_end(items_list)
        tail_idx = self._tail_protect_start(items_list, self._keep_recent)

        # Nothing in the middle to compress (head and tail meet or overlap).
        if tail_idx <= head_idx:
            return CompressedTrajectory(
                items=list(items_list),
                items_before=before,
                items_after=before,
                notes=["no_middle_to_compress"],
            )

        head = items_list[:head_idx]
        middle = items_list[head_idx:tail_idx]
        tail = items_list[tail_idx:]

        # Render middle for the summariser. We feed plain {role, content}
        # so the summariser's existing chat-message contract is honoured.
        plain = items_to_plain_text(middle)
        notes: list[str] = []
        summary_text = ""
        try:
            summary_text = (self._summarizer.summarize(plain) or "").strip()
        except Exception as exc:  # noqa: BLE001  # silent-ok: best-effort
            notes.append(f"summarizer_failed: {type(exc).__name__}")

        if not summary_text:
            if not notes:
                notes.append("summarizer_returned_empty")
            # Drop the middle but leave a placeholder so the gap is visible.
            placeholder = MessageItem(
                agent_name=self._summary_agent,
                content="[trajectory middle dropped — summariser unavailable]",
            )
            new_items = [*head, placeholder, *tail]
            return CompressedTrajectory(
                items=new_items,
                items_before=before,
                items_after=len(new_items),
                notes=notes,
            )

        synth = MessageItem(
            agent_name=self._summary_agent,
            content=format_structured_summary(summary_text),
        )
        new_items = [*head, synth, *tail]
        return CompressedTrajectory(
            items=new_items,
            items_before=before,
            items_after=len(new_items),
            summary_text=summary_text,
            notes=notes,
        )

    # ------------------------------------------------------------------
    # Boundary picking
    # ------------------------------------------------------------------

    @staticmethod
    def _head_protect_end(items: list[RunItem]) -> int:
        """Return index just past the protected head.

        Convention: keep the first non-empty user message *and* any
        leading framework items that precede it (system-style messages
        from prompt prefiltering live there). Falls back to the first
        item when no user message is present at all.
        """

        for idx, item in enumerate(items):
            if isinstance(item, UserMessageItem) and item.content:
                return idx + 1
        return 1  # safest fallback: protect at least one item

    @staticmethod
    def _tail_protect_start(items: list[RunItem], keep_turns: int) -> int:
        """Return index where the protected tail begins.

        Walks backwards counting "user-message turns". A turn includes
        everything from the user message through the last item before
        the next user message (so all assistant text + tool calls +
        tool outputs land in the same turn).
        """

        if not items:
            return 0
        turn_count = 0
        # Walk backwards to find the start of the Nth-from-last turn.
        for idx in range(len(items) - 1, -1, -1):
            item = items[idx]
            if isinstance(item, UserMessageItem):
                turn_count += 1
                if turn_count >= keep_turns:
                    return idx
        # Fewer turns than we want to keep — protect everything.
        return 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def items_to_plain_text(items: Iterable[RunItem]) -> list[dict[str, str]]:
    """Render *items* as a flat list of ``{"role", "content"}`` dicts.

    Tool calls collapse to ``role="tool_call"`` lines bearing
    ``tool_name(args_keys)`` for context; tool outputs collapse to a
    ``role="tool"`` line carrying the JSON-ish string of the data.
    Handoff and guardrail bookkeeping items are skipped — they don't
    add anything a summariser can paraphrase usefully.
    """

    out: list[dict[str, str]] = []
    for item in items:
        if isinstance(item, UserMessageItem):
            out.append({"role": "user", "content": item.content or ""})
        elif isinstance(item, MessageItem):
            out.append({"role": "assistant", "content": item.content or ""})
        elif isinstance(item, ToolCallItem):
            tool_name = getattr(item, "tool_name", "") or "tool"
            args = getattr(item, "arguments", None)
            arg_keys = ""
            if isinstance(args, dict):
                arg_keys = ", ".join(sorted(args.keys()))
            out.append(
                {
                    "role": "tool_call",
                    "content": f"{tool_name}({arg_keys})",
                }
            )
        elif isinstance(item, ToolOutputItem):
            data = getattr(item, "output", None)
            text = "" if data is None else str(data)
            if len(text) > 500:
                text = text[:500] + "…"
            out.append({"role": "tool", "content": text})
        # Handoff / guardrail / reasoning items are intentionally skipped.
    return out
