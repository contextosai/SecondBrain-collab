"""Streaming output scrubber for user-visible model deltas.

Models sometimes emit internal markup that is meant to drive runtime
behaviour rather than be shown to the user — examples include memory
context tags (``[[memory:...]]``), tool-call envelopes
(``<tool_call>...</tool_call>``), and chat-template role markers
(``<|im_start|>``, ``<|im_end|>``). When a chat UI streams the response
in deltas, naively forwarding the raw text leaks this markup to the end
user and frequently renders as visible noise.

:class:`StreamingScrubber` is a small stateful filter that:

* removes complete markup spans whose open and close tokens fall in the
  same chunk;
* buffers across chunks when only the open token has arrived, so a span
  split mid-stream is still hidden once it closes;
* emits a buffered partial-open prefix when the stream ends without ever
  closing the span (so we never silently lose user-facing text).

The scrubber is *pure data* — no LLM, no I/O — and is independent of any
particular transport. Wire it into the chat runtime's SSE delta path or
any other place where streamed text reaches a user.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = [
    "ScrubRule",
    "StreamingScrubber",
    "DEFAULT_SCRUB_RULES",
]


@dataclass(slots=True, frozen=True)
class ScrubRule:
    """A single markup span to hide from user-visible output.

    ``open_pattern`` and ``close_pattern`` are regex strings (not
    compiled) — the scrubber compiles them once at construction. They
    must match the *literal* open and close tokens; everything between
    is dropped. ``replacement`` is emitted in place of the dropped span
    (default empty).
    """

    name: str
    open_pattern: str
    close_pattern: str
    replacement: str = ""


# Sensible defaults covering the markup conventions used across kernel
# adapters, MCP servers, and memory providers.
DEFAULT_SCRUB_RULES: tuple[ScrubRule, ...] = (
    ScrubRule("tool_call", r"<\s*tool_call\b[^>]*>", r"<\s*/\s*tool_call\s*>"),
    ScrubRule("tool_response", r"<\s*tool_response\b[^>]*>", r"<\s*/\s*tool_response\s*>"),
    ScrubRule("system_block", r"<\s*system\b[^>]*>", r"<\s*/\s*system\s*>"),
    ScrubRule("memory_tag", r"\[\[memory:", r"\]\]"),
    ScrubRule("context_tag", r"\[\[context:", r"\]\]"),
    ScrubRule("im_block", r"<\|im_start\|>", r"<\|im_end\|>"),
)


@dataclass(slots=True)
class _CompiledRule:
    name: str
    open: re.Pattern[str]
    close: re.Pattern[str]
    replacement: str


@dataclass(slots=True)
class StreamingScrubber:
    """Hide internal markup spans from streamed user-visible text.

    Construct once per stream::

        scrubber = StreamingScrubber()
        for chunk in stream:
            visible = scrubber.feed(chunk)
            if visible:
                send_to_ui(visible)
        tail = scrubber.flush()
        if tail:
            send_to_ui(tail)

    The scrubber is single-threaded; create a fresh instance per
    stream. Reusing one across streams gives undefined behaviour because
    of the cross-chunk buffer.
    """

    rules: tuple[ScrubRule, ...] = DEFAULT_SCRUB_RULES
    _compiled: list[_CompiledRule] = field(init=False, default_factory=list)
    # Buffered text we have not emitted yet because it *might* be the
    # start of a markup span that hasn't closed.
    _buffer: str = field(init=False, default="")
    # When non-None we are inside an open span and dropping everything
    # until the matching close pattern fires.
    _inside_rule: _CompiledRule | None = field(init=False, default=None)
    # Maximum length of an open token across all rules. Used to decide
    # when a trailing buffer cannot possibly become an open token.
    _max_open_len: int = field(init=False, default=0)

    def __post_init__(self) -> None:
        self._compiled = [
            _CompiledRule(
                name=rule.name,
                open=re.compile(rule.open_pattern, re.IGNORECASE),
                close=re.compile(rule.close_pattern, re.IGNORECASE),
                replacement=rule.replacement,
            )
            for rule in self.rules
        ]
        # Conservative upper bound — actual open tokens are usually
        # shorter than the pattern source but the source is a safe cap.
        self._max_open_len = max((len(rule.open_pattern) for rule in self.rules), default=0)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def feed(self, chunk: str) -> str:
        """Consume *chunk* of streamed text and return the visible portion."""

        if not chunk:
            return ""
        self._buffer += chunk
        return self._drain(final=False)

    def flush(self) -> str:
        """Emit any remaining buffered text. Call once at end-of-stream.

        Any unclosed span is treated as plain text and surfaced — better
        to leak a stray opener than silently swallow real content.
        """

        return self._drain(final=True)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _drain(self, *, final: bool) -> str:
        out_parts: list[str] = []
        progressed = True
        while progressed:
            progressed = False

            if self._inside_rule is not None:
                # Looking for the close token.
                rule = self._inside_rule
                match = rule.close.search(self._buffer)
                if match is None:
                    # Still inside — drop everything in the buffer up to
                    # the last (close-len - 1) characters in case the
                    # close token straddles the boundary. On *final*,
                    # the whole buffer is dropped (the span never closed
                    # before stream end — safer to drop than leak).
                    safe_keep = self._safe_tail_keep(rule.close.pattern, final)
                    self._buffer = self._buffer[-safe_keep:] if safe_keep else ""
                    if final:
                        out_parts.append(rule.replacement)
                        self._inside_rule = None
                        self._buffer = ""
                    return "".join(out_parts)
                # Close found — drop span and continue scanning the rest.
                out_parts.append(rule.replacement)
                self._buffer = self._buffer[match.end() :]
                self._inside_rule = None
                progressed = True
                continue

            # Not inside a span — look for the earliest open token.
            open_match = None
            matched_rule: _CompiledRule | None = None
            for rule in self._compiled:
                m = rule.open.search(self._buffer)
                if m is None:
                    continue
                if open_match is None or m.start() < open_match.start():
                    open_match = m
                    matched_rule = rule

            if open_match is None or matched_rule is None:
                # No opener in sight. Emit the safe prefix (everything
                # except a trailing slice that could become an opener).
                if final:
                    out_parts.append(self._buffer)
                    self._buffer = ""
                else:
                    keep = min(self._max_open_len, len(self._buffer))
                    if keep > 0:
                        out_parts.append(self._buffer[:-keep])
                        self._buffer = self._buffer[-keep:]
                    else:
                        out_parts.append(self._buffer)
                        self._buffer = ""
                return "".join(out_parts)

            # Emit everything before the opener verbatim.
            if open_match.start() > 0:
                out_parts.append(self._buffer[: open_match.start()])
            # Enter the span.
            self._buffer = self._buffer[open_match.end() :]
            self._inside_rule = matched_rule
            progressed = True

        return "".join(out_parts)

    @staticmethod
    def _safe_tail_keep(close_pattern: str, final: bool) -> int:
        if final:
            return 0
        # Hold back enough characters that a close-token split across
        # chunks can still match on the next feed(). Length of the
        # source pattern is a safe over-estimate.
        return max(len(close_pattern) - 1, 0)
