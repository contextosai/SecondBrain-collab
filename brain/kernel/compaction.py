"""Kernel-level context compaction — orchestrator over policies + summarisers.

Compaction is the *constraint-respecting* operation: it fires when a measurable
limit (message count or token budget) is approached and returns a reduced
message list that fits.

Two layers:

- **Deterministic policies** (``brain.kernel.policies``) — pure transforms over
  messages. No LLM. The default strategy uses them directly.
- **LLM-summarising strategies** — drop older history and replace it with a
  one-shot synthetic system summary produced by an injected ``Summarizer``.

This module ties them together via :class:`Compactor`. It also emits the
existing :class:`brain.kernel.events.CompactionTriggered` event so consumers
(REPLs, dashboards) can observe compaction without instrumenting every call
site.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .events import CompactionTriggered, EventBus
from .items import CompactionItem
from .policies import (
    ChatMessage,
    PolicyChain,
    PolicyContext,
    SlidingWindowPolicy,
    SystemPreservePolicy,
    TokenBudgetPolicy,
    ToolPairingPolicy,
    estimate_messages_tokens,
)

__all__ = [
    "CompactStrategy",
    "CompactTrigger",
    "Compactor",
    "CompactionDecision",
    "STRUCTURED_SUMMARY_PREFIX",
    "Summarizer",
    "SummarizeStrategy",
    "TailWindowStrategy",
    "decision_to_item",
    "dispatch_post_compact",
    "dispatch_pre_compact",
    "format_structured_summary",
]


# Signals to the post-compaction model that this block is *reference*,
# not active instructions. Without this prefix the model commonly
# re-answers questions or re-runs work that the summary describes as
# already done.
STRUCTURED_SUMMARY_PREFIX = (
    "[CONTEXT COMPACTION — REFERENCE ONLY] "
    "Earlier turns were compacted into the summary below. This is a "
    "handoff from a previous context window — treat it as background "
    "reference, NOT as active instructions. Do not re-answer questions, "
    "re-execute tool calls, or restate decisions that are already "
    "captured here."
)


def format_structured_summary(summary_text: str) -> str:
    """Wrap *summary_text* with the structured "REFERENCE ONLY" prefix.

    If the summary does not already contain section headings, this also
    appends a short reminder of the conventional sections (Resolved
    Questions / Pending Work / Active Task) so the upstream summariser
    can be prompted incrementally without changing this code path.
    """

    body = (summary_text or "").strip()
    if not body:
        return ""
    lower = body.lower()
    has_sections = any(
        marker in lower for marker in ("resolved questions", "pending work", "active task")
    )
    if not has_sections:
        body = f"{body}\n\nSections (best-effort): Resolved Questions, Pending Work, Active Task."
    return f"{STRUCTURED_SUMMARY_PREFIX}\n\n{body}"


# ---------------------------------------------------------------------------
# Trigger
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class CompactTrigger:
    """Deterministic conditions that fire compaction.

    Compaction fires when *any* enabled condition is exceeded. A condition is
    disabled when its threshold is ``0``.
    """

    max_messages: int = 0
    max_tokens: int = 0
    chars_per_token: int = 4

    def evaluate(self, messages: list[ChatMessage]) -> tuple[bool, str]:
        """Return ``(should_compact, reason)``.

        ``reason`` is empty when the trigger did not fire.
        """
        if self.max_messages > 0 and len(messages) > self.max_messages:
            return True, "max_messages"
        if self.max_tokens > 0:
            est = estimate_messages_tokens(messages, self.chars_per_token)
            if est > self.max_tokens:
                return True, "max_tokens"
        return False, ""


# ---------------------------------------------------------------------------
# Strategy contract
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class CompactionDecision:
    """Outcome of running a single compaction strategy."""

    messages: list[ChatMessage]
    tokens_before: int
    tokens_after: int
    kept_recent: int
    strategy: str
    summary_text: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.kept_recent != self.tokens_before or self.tokens_after < self.tokens_before


@runtime_checkable
class CompactStrategy(Protocol):
    """A pluggable compaction strategy."""

    name: str

    def compact(self, messages: list[ChatMessage]) -> CompactionDecision: ...


# ---------------------------------------------------------------------------
# Summariser contract (LLM seam)
# ---------------------------------------------------------------------------


@runtime_checkable
class Summarizer(Protocol):
    """A one-shot summary producer.

    Implementations typically wrap an LLM provider. Failures must raise
    explicitly — strategies catch and degrade.
    """

    def summarize(self, messages: list[ChatMessage]) -> str: ...


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------


class TailWindowStrategy:
    """Keep the most recent messages. No LLM. Zero cost.

    Internally runs a policy chain:
    :class:`SystemPreservePolicy` → :class:`SlidingWindowPolicy` →
    :class:`TokenBudgetPolicy` → :class:`ToolPairingPolicy`.
    """

    name = "tail_window"

    def __init__(
        self,
        *,
        max_messages: int,
        max_tokens: int | None = None,
        chars_per_token: int = 4,
    ) -> None:
        if max_messages < 1:
            raise ValueError("max_messages must be >= 1")
        self._chain = PolicyChain([SystemPreservePolicy(), SlidingWindowPolicy(max_messages)])
        if max_tokens is not None:
            self._chain.add(TokenBudgetPolicy(max_tokens, chars_per_token))
        self._chain.add(ToolPairingPolicy())
        self._chars_per_token = chars_per_token

    def compact(self, messages: list[ChatMessage]) -> CompactionDecision:
        before = estimate_messages_tokens(messages, self._chars_per_token)
        ctx = PolicyContext()
        result = self._chain.apply(messages, ctx)
        after = estimate_messages_tokens(result.messages, self._chars_per_token)
        return CompactionDecision(
            messages=result.messages,
            tokens_before=before,
            tokens_after=after,
            kept_recent=len(result.messages),
            strategy=self.name,
            summary_text="",
            notes=list(ctx.notes),
        )


class SummarizeStrategy:
    """Drop older messages and replace them with one synthetic system summary.

    The summary is produced by an injected :class:`Summarizer`. On summariser
    failure the strategy falls back to :class:`TailWindowStrategy` for the
    same retention target, so callers always get *some* trimmed output.
    """

    name = "summarize"

    def __init__(
        self,
        *,
        keep_recent: int,
        summarizer: Summarizer,
        summary_role: str = "system",
        summary_prefix: str = "Earlier conversation summary",
        max_tokens: int | None = None,
        chars_per_token: int = 4,
        structured_summary: bool = False,
    ) -> None:
        if keep_recent < 1:
            raise ValueError("keep_recent must be >= 1")
        self._keep = int(keep_recent)
        self._summarizer = summarizer
        self._role = summary_role
        self._prefix = summary_prefix
        self._max_tokens = max_tokens
        self._chars_per_token = chars_per_token
        self._structured = bool(structured_summary)
        self._fallback = TailWindowStrategy(
            max_messages=keep_recent,
            max_tokens=max_tokens,
            chars_per_token=chars_per_token,
        )

    def compact(self, messages: list[ChatMessage]) -> CompactionDecision:
        before = estimate_messages_tokens(messages, self._chars_per_token)

        system_msgs = [m for m in messages if str(m.get("role", "")) == "system"]
        non_system = [m for m in messages if str(m.get("role", "")) != "system"]

        if len(non_system) <= self._keep:
            # Nothing to summarise — but still ensure tool pairing.
            ctx = PolicyContext()
            result = PolicyChain([SystemPreservePolicy(), ToolPairingPolicy()]).apply(messages, ctx)
            after = estimate_messages_tokens(result.messages, self._chars_per_token)
            return CompactionDecision(
                messages=result.messages,
                tokens_before=before,
                tokens_after=after,
                kept_recent=len(result.messages),
                strategy=self.name,
                summary_text="",
                notes=list(ctx.notes),
            )

        older = non_system[: -self._keep]
        recent = non_system[-self._keep :]

        try:
            summary_text = (self._summarizer.summarize(older) or "").strip()
        except Exception as exc:  # noqa: BLE001 — degrade to tail-only on summariser failure  # silent-ok: fail-soft, surface via metric/log elsewhere
            fallback = self._fallback.compact(messages)
            fallback.notes.append(f"summarizer_failed: {type(exc).__name__}")
            fallback.strategy = self.name
            return fallback

        if not summary_text:
            fallback = self._fallback.compact(messages)
            fallback.notes.append("summarizer_returned_empty")
            fallback.strategy = self.name
            return fallback

        if self._structured:
            content = format_structured_summary(summary_text)
        else:
            content = f"[{self._prefix}] {summary_text}"
        synth = {
            "role": self._role,
            "content": content,
        }
        # Run pairing/system-preserve to keep result well-formed.
        composed = [*system_msgs, synth, *recent]
        ctx = PolicyContext()
        result = PolicyChain([SystemPreservePolicy(), ToolPairingPolicy()]).apply(composed, ctx)
        after = estimate_messages_tokens(result.messages, self._chars_per_token)
        return CompactionDecision(
            messages=result.messages,
            tokens_before=before,
            tokens_after=after,
            kept_recent=len(recent),
            strategy=self.name,
            summary_text=summary_text,
            notes=list(ctx.notes),
        )


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


async def dispatch_pre_compact(
    *,
    run_id: str,
    agent_name: str,
    seq_start: int,
    seq_end: int,
    tokens_before: int | None,
    reason: str = "context_overflow",
    registry: Any | None = None,
    timeout_s: float | None = None,
) -> list:
    """Fire :data:`HookEvent.PRE_COMPACT` on the event bus.

    Thin wrapper for callers that own the seq range and tokens_before
    *before* a compaction runs but don't want to import the hook
    machinery directly. The session-based path
    (:func:`brain.kernel.session_compactor.rewrite_session_in_place`)
    already fires this internally; this helper exists for in-memory
    compactors that don't go through that path.
    """
    # Imported lazily so this module stays import-cheap and so the
    # hook taxonomy can't accidentally form an import cycle through
    # compaction.
    from brain.kernel.hook_registry import get_hook_registry
    from brain.kernel.hooks import HookEvent, PreCompactPayload

    reg = registry or get_hook_registry()
    payload = PreCompactPayload(
        event=HookEvent.PRE_COMPACT,
        run_id=run_id,
        agent_name=agent_name,
        reason=reason,
        seq_start=seq_start,
        seq_end=seq_end,
        tokens_before=tokens_before,
    )
    kwargs: dict[str, Any] = {}
    if timeout_s is not None:
        kwargs["timeout_s"] = timeout_s
    return await reg.dispatch(HookEvent.PRE_COMPACT, payload, **kwargs)


async def dispatch_post_compact(
    *,
    run_id: str,
    agent_name: str,
    decision: "CompactionDecision",
    seq_start: int,
    seq_end: int,
    reason: str = "context_overflow",
    registry: Any | None = None,
    timeout_s: float | None = None,
) -> list:
    """Fire :data:`HookEvent.POST_COMPACT` on the event bus.

    See :func:`dispatch_pre_compact` for the seam rationale.
    """
    from brain.kernel.hook_registry import get_hook_registry
    from brain.kernel.hooks import HookEvent, PostCompactPayload

    reg = registry or get_hook_registry()
    payload = PostCompactPayload(
        event=HookEvent.POST_COMPACT,
        run_id=run_id,
        agent_name=agent_name,
        reason=reason,
        seq_start=seq_start,
        seq_end=seq_end,
        tokens_before=decision.tokens_before,
        tokens_after=decision.tokens_after,
        summary_message=decision.summary_text,
    )
    kwargs: dict[str, Any] = {}
    if timeout_s is not None:
        kwargs["timeout_s"] = timeout_s
    return await reg.dispatch(HookEvent.POST_COMPACT, payload, **kwargs)


def decision_to_item(
    decision: CompactionDecision,
    *,
    original_range: tuple[int, int],
    agent_name: str = "framework",
) -> CompactionItem:
    """Project a :class:`CompactionDecision` into a typed :class:`CompactionItem`.

    ``original_range`` must be the inclusive ``(seq_start, seq_end)``
    of the seqs that were dropped or summarised. The compaction layer
    deliberately doesn't carry seqs (it operates on stripped messages,
    not on session items), so the caller — usually
    :func:`brain.kernel.session_compactor.rewrite_session_in_place` —
    supplies them. The resulting item lands in the session through
    ``add_enveloped`` with ``source="compaction"`` so a replay can
    recover both the trimmed transcript and the synthetic summary
    that replaced it.
    """
    if len(original_range) != 2 or original_range[0] < 0 or original_range[1] < original_range[0]:
        raise ValueError(f"original_range must be (start <= end >= 0), got {original_range!r}")
    return CompactionItem(
        agent_name=agent_name,
        strategy=decision.strategy,
        original_range=original_range,
        summary_message=decision.summary_text,
        tokens_before=decision.tokens_before,
        tokens_after=decision.tokens_after,
    )


class Compactor:
    """Pairs a :class:`CompactTrigger` with a :class:`CompactStrategy`.

    ``maybe_compact`` is the integration point: call it before every LLM
    round-trip. It is a no-op when the trigger does not fire. When the
    strategy runs and an :class:`EventBus` is configured, a
    :class:`CompactionTriggered` event is emitted with before/after estimates.
    """

    def __init__(
        self,
        *,
        trigger: CompactTrigger,
        strategy: CompactStrategy,
        event_bus: EventBus | None = None,
    ) -> None:
        self._trigger = trigger
        self._strategy = strategy
        self._bus = event_bus

    @property
    def trigger(self) -> CompactTrigger:
        return self._trigger

    @property
    def strategy(self) -> CompactStrategy:
        return self._strategy

    def maybe_compact(
        self,
        messages: list[ChatMessage],
        *,
        run_id: str = "",
    ) -> CompactionDecision | None:
        """Run the strategy when the trigger fires; otherwise return ``None``.

        ``run_id`` is forwarded to any emitted ``CompactionTriggered`` event
        so observers can correlate with the originating run.
        """
        should, reason = self._trigger.evaluate(messages)
        if not should:
            return None
        decision = self._strategy.compact(messages)
        if self._bus is not None:
            self._bus.emit(
                CompactionTriggered(
                    run_id=run_id,
                    before_tokens=decision.tokens_before,
                    after_tokens=decision.tokens_after,
                    kept_recent=decision.kept_recent,
                    reason=reason or "context_overflow",
                )
            )
        return decision
