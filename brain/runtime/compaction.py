"""Context compaction with overflow-retry.

When a conversation history grows past what a provider can accept, callers
typically have one of three options:

1. truncate the oldest turns (lossy, no record of what was dropped)
2. summarize the oldest turns into a single condensed entry (lossy but
   preserves intent — the loss is *recorded*)
3. fail the call

This module implements option (2) as a first-class operation:

* :class:`CompactionEntry` — the structured summary itself, kept inline as a
  system-role message so retrieval and replay treat it the same as any other
  history item.
* :class:`Compactor` Protocol — strategy that turns a list of messages into a
  short summary string. :class:`HeuristicCompactor` (deterministic, no LLM)
  is the default; :class:`LLMCompactor` uses a provider for higher quality.
* :func:`compact_history` — produces a new history that fits ``max_tokens``,
  keeping the system prompt + ``kept_recent`` most recent messages.
* :func:`with_compaction_retry` — wraps any callable that takes ``messages``;
  on :class:`brain.errors.TokenBudgetExceededError` it compacts once and
  retries. Emits :class:`CompactionTriggered` on the supplied event bus so
  observers can record what happened.

Token counting is cheap-and-cheerful by default (``len(text) // 4``); pass a
custom ``token_counter`` if you have a real tokenizer available.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Protocol, runtime_checkable

from brain.errors import TokenBudgetExceededError
from brain.kernel.events import CompactionTriggered, EventBus


__all__ = [
    "CompactionEntry",
    "CompactionResult",
    "Compactor",
    "HeuristicCompactor",
    "LLMCompactor",
    "compact_history",
    "estimate_tokens",
    "with_compaction_retry",
]


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


Message = Mapping[str, Any]
TokenCounter = Callable[[str], int]


def estimate_tokens(text: str) -> int:
    """Cheap heuristic token estimate (~4 chars per token).

    Replace with a real tokenizer (tiktoken, cohere, anthropic.count_tokens)
    by passing a ``token_counter`` to the API surfaces in this module.
    """
    if not text:
        return 0
    return max(1, len(text) // 4)


def _message_text(message: Message) -> str:
    """Best-effort text extraction from a chat-style message dict."""
    content = message.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # OpenAI / Anthropic content blocks: list of {"type": "...", "text": "..."}
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                txt = block.get("text") or block.get("content") or ""
                if isinstance(txt, str):
                    parts.append(txt)
        return "\n".join(parts)
    return str(content)


def _message_tokens(message: Message, counter: TokenCounter) -> int:
    return counter(_message_text(message))


def _history_tokens(history: Iterable[Message], counter: TokenCounter) -> int:
    return sum(_message_tokens(m, counter) for m in history)


# ---------------------------------------------------------------------------
# CompactionEntry / CompactionResult
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompactionEntry:
    """A structured summary of N consecutive messages.

    Materialised back into a chat history as a single ``system`` message:
    the body starts with ``[compaction]`` so callers can detect it on
    re-read, and the metadata fields describe what was condensed.
    """

    summary: str
    summarised_count: int
    before_tokens: int
    after_tokens: int
    role_breakdown: Mapping[str, int] = field(default_factory=dict)
    reason: str = "context_overflow"
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def to_message(self) -> dict[str, Any]:
        """Render this entry as a system-role message ready to insert into history."""
        return {
            "role": "system",
            "content": f"[compaction] {self.summary}",
            "metadata": {
                "kind": "compaction",
                "summarised_count": self.summarised_count,
                "before_tokens": self.before_tokens,
                "after_tokens": self.after_tokens,
                "role_breakdown": dict(self.role_breakdown),
                "reason": self.reason,
                "created_at_ms": self.created_at_ms,
            },
        }


@dataclass(frozen=True)
class CompactionResult:
    """Output of :func:`compact_history`."""

    history: list[dict[str, Any]]
    entry: CompactionEntry | None
    fit: bool  # True if the new history fits within max_tokens

    @property
    def changed(self) -> bool:
        return self.entry is not None


# ---------------------------------------------------------------------------
# Compactor strategies
# ---------------------------------------------------------------------------


@runtime_checkable
class Compactor(Protocol):
    """Strategy that condenses a list of messages into a short summary string."""

    def compact(self, messages: list[Message], *, reason: str) -> str: ...


class HeuristicCompactor:
    """Deterministic, LLM-free summariser.

    Produces a bulleted digest of role + first ``snippet_chars`` of each
    message's text. Useful in tests, offline, and as a safety fallback when
    the LLM-based summariser fails.
    """

    def __init__(self, *, snippet_chars: int = 80) -> None:
        self._snippet_chars = max(20, int(snippet_chars))

    def compact(self, messages: list[Message], *, reason: str) -> str:
        if not messages:
            return f"(empty compaction; reason={reason})"
        bullets: list[str] = []
        for msg in messages:
            role = str(msg.get("role", "?"))
            text = _message_text(msg).strip().replace("\n", " ")
            if len(text) > self._snippet_chars:
                text = text[: self._snippet_chars - 1] + "…"
            bullets.append(f"- {role}: {text}" if text else f"- {role}: (empty)")
        header = (
            f"Condensed {len(messages)} earlier message(s); reason={reason}."
            " Each bullet preserves role + opening of original content."
        )
        return header + "\n" + "\n".join(bullets)


class LLMCompactor:
    """Summariser that calls an :class:`LLMProvider` to produce the digest.

    The provider is called with a single user message asking for a concise
    bullet summary preserving facts, decisions, and open loops. On any
    exception (rate limit, network, parse) we fall back to the supplied
    heuristic — compaction must never block a retry.
    """

    _SYSTEM_PROMPT = (
        "You compress conversation transcripts. Produce a concise bullet "
        "summary that preserves: stated facts, decisions, open questions, "
        "and any unresolved tool calls. Use 5–12 bullets. No preamble."
    )

    def __init__(
        self,
        provider: Any,  # LLMProvider — typed loosely to avoid import cycle
        *,
        fallback: Compactor | None = None,
        max_input_chars: int = 12_000,
    ) -> None:
        self._provider = provider
        self._fallback = fallback or HeuristicCompactor()
        self._max_input_chars = int(max_input_chars)

    def compact(self, messages: list[Message], *, reason: str) -> str:
        if not messages:
            return self._fallback.compact(messages, reason=reason)
        transcript = self._render_transcript(messages)
        try:
            result = self._provider.generate(
                messages=[
                    {"role": "system", "content": self._SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            f"Transcript to compact (reason={reason}):\n\n"
                            f"{transcript}"
                        ),
                    },
                ],
                tools=[],
                tool_choice="none",
                stream=False,
                timeout_s=30,
            )
            text = (getattr(result, "text", "") or "").strip()
            if not text:
                return self._fallback.compact(messages, reason=reason)
            return text
        except Exception:  # noqa: BLE001 — fallback path is intentional
            return self._fallback.compact(messages, reason=reason)

    def _render_transcript(self, messages: list[Message]) -> str:
        out: list[str] = []
        budget = self._max_input_chars
        for msg in messages:
            role = str(msg.get("role", "?"))
            text = _message_text(msg).strip()
            line = f"[{role}] {text}"
            if len(line) > budget:
                line = line[: max(0, budget - 1)] + "…"
                out.append(line)
                break
            out.append(line)
            budget -= len(line) + 1
            if budget <= 0:
                break
        return "\n".join(out)


# ---------------------------------------------------------------------------
# compact_history
# ---------------------------------------------------------------------------


def _split_history(
    history: list[Message],
    *,
    kept_recent: int,
) -> tuple[list[Message], list[Message], list[Message]]:
    """Split into (head_system, middle_to_compact, tail_recent).

    The leading system message (if any) is always kept verbatim. Among the
    rest, the last ``kept_recent`` messages are also kept verbatim and
    everything between them and the head is candidate for compaction.
    """
    if not history:
        return [], [], []
    head: list[Message] = []
    body = list(history)
    if body and body[0].get("role") == "system":
        head.append(body.pop(0))
    if kept_recent <= 0:
        return head, body, []
    if len(body) <= kept_recent:
        return head, [], body
    middle = body[: len(body) - kept_recent]
    tail = body[len(body) - kept_recent :]
    return head, middle, tail


def compact_history(
    history: list[Message],
    *,
    max_tokens: int,
    kept_recent: int = 4,
    compactor: Compactor | None = None,
    token_counter: TokenCounter = estimate_tokens,
    reason: str = "context_overflow",
) -> CompactionResult:
    """Return a history that fits within ``max_tokens``, summarising the middle.

    Strategy:

    1. preserve the leading system message (if any) and the last
       ``kept_recent`` messages exactly
    2. summarise everything in between via *compactor*, inserted as a single
       system-role compaction entry
    3. if the result still doesn't fit, peel further messages from the start
       of the tail into the entry until it fits or the tail is exhausted

    If the original history already fits, returns the input unchanged with
    ``entry=None`` and ``fit=True``.
    """
    if max_tokens <= 0:
        raise ValueError("max_tokens must be positive")
    counter = token_counter
    history_list = [dict(m) for m in history]
    current_tokens = _history_tokens(history_list, counter)
    if current_tokens <= max_tokens:
        return CompactionResult(history=history_list, entry=None, fit=True)

    compactor_impl = compactor or HeuristicCompactor()
    head, middle, tail = _split_history(history_list, kept_recent=kept_recent)

    role_breakdown: dict[str, int] = {}
    for m in middle:
        role_breakdown[str(m.get("role", "?"))] = (
            role_breakdown.get(str(m.get("role", "?")), 0) + 1
        )

    summary = compactor_impl.compact(middle, reason=reason)
    entry = CompactionEntry(
        summary=summary,
        summarised_count=len(middle),
        before_tokens=current_tokens,
        after_tokens=0,  # filled in below
        role_breakdown=role_breakdown,
        reason=reason,
    )
    new_history = list(head) + [entry.to_message()] + list(tail)
    after_tokens = _history_tokens(new_history, counter)

    # If still too long, peel from tail head-side until it fits.
    while after_tokens > max_tokens and tail:
        absorbed = tail.pop(0)
        role_breakdown[str(absorbed.get("role", "?"))] = (
            role_breakdown.get(str(absorbed.get("role", "?")), 0) + 1
        )
        # Re-summarise: append the absorbed message into the digest body.
        absorbed_text = _message_text(absorbed).strip().replace("\n", " ")
        if len(absorbed_text) > 80:
            absorbed_text = absorbed_text[:79] + "…"
        summary = (
            summary
            + f"\n- {absorbed.get('role', '?')}: {absorbed_text}"
        )
        entry = CompactionEntry(
            summary=summary,
            summarised_count=entry.summarised_count + 1,
            before_tokens=current_tokens,
            after_tokens=0,
            role_breakdown=dict(role_breakdown),
            reason=reason,
        )
        new_history = list(head) + [entry.to_message()] + list(tail)
        after_tokens = _history_tokens(new_history, counter)

    fit = after_tokens <= max_tokens
    final_entry = CompactionEntry(
        summary=entry.summary,
        summarised_count=entry.summarised_count,
        before_tokens=current_tokens,
        after_tokens=after_tokens,
        role_breakdown=dict(role_breakdown),
        reason=reason,
    )
    # Replace the placeholder entry message so its metadata reflects after_tokens.
    new_history = list(head) + [final_entry.to_message()] + list(tail)
    return CompactionResult(history=new_history, entry=final_entry, fit=fit)


# ---------------------------------------------------------------------------
# with_compaction_retry
# ---------------------------------------------------------------------------


def with_compaction_retry(
    call: Callable[..., Any],
    history: list[Message],
    *,
    max_tokens: int,
    kept_recent: int = 4,
    compactor: Compactor | None = None,
    token_counter: TokenCounter = estimate_tokens,
    event_bus: EventBus | None = None,
    run_id: str = "",
    extra_kwargs: Mapping[str, Any] | None = None,
) -> Any:
    """Invoke *call* with ``messages=history``; on overflow, compact and retry.

    The retry fires only once. If the second call also overflows, the
    resulting :class:`TokenBudgetExceededError` is re-raised so callers can
    surface the failure to the user. ``call`` is expected to accept a
    ``messages`` keyword argument and any additional keys passed via
    ``extra_kwargs``.
    """
    kwargs = dict(extra_kwargs or {})
    try:
        return call(messages=list(history), **kwargs)
    except TokenBudgetExceededError:
        result = compact_history(
            list(history),
            max_tokens=max_tokens,
            kept_recent=kept_recent,
            compactor=compactor,
            token_counter=token_counter,
            reason="context_overflow",
        )
        if event_bus is not None and result.entry is not None:
            event_bus.emit(
                CompactionTriggered(
                    run_id=run_id,
                    before_tokens=result.entry.before_tokens,
                    after_tokens=result.entry.after_tokens,
                    kept_recent=kept_recent,
                    reason=result.entry.reason,
                )
            )
        return call(messages=result.history, **kwargs)
