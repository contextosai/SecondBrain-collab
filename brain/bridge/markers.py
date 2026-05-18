"""Result-body protocol markers.

When a result body STARTS with one of these markers, the channel
delivery layer treats the task specially. This is how the bridge
collapses N redundant tasks into one user-facing reply, or marks
internally-handled tasks as not requiring delivery.

Marker grammar (case-insensitive, must be the first non-whitespace
token on the first line; arguments are separated by ``:``):

    [deduped: <other_task_id>]   — silently archive; canonical reply lives
                                    in the other task's result
    [no-send]                    — archive, no reply (internally handled)
    [REPLIED]                    — reply already sent through another path
    [file: <path>]               — attach file alongside body
    [send: <path>]               — alias for [file: ...]
    [attach: <path>]             — alias for [file: ...]

The body following the marker line is the human-facing reply (may be
empty for ``no-send``/``REPLIED``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

DEDUPED_MARKER = "deduped"
NO_SEND_MARKER = "no-send"
REPLIED_MARKER = "replied"
FILE_MARKER_PREFIXES: tuple[str, ...] = ("file", "send", "attach")

_MARKER_RE = re.compile(
    r"^\s*\[(?P<name>[A-Za-z][A-Za-z0-9_-]*)(?:\s*:\s*(?P<arg>[^\]]*))?\]\s*",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ResultBody:
    """Parsed result body: residual text + extracted markers."""

    text: str = ""
    deduped_with: Optional[str] = None
    no_send: bool = False
    already_replied: bool = False
    attachments: list[str] = field(default_factory=list)
    unknown_markers: list[tuple[str, str]] = field(default_factory=list)

    @property
    def should_deliver(self) -> bool:
        """Whether the delivery channel should send a reply to the user."""
        return not (self.no_send or self.already_replied or self.deduped_with)


def parse_result_markers(body: str) -> ResultBody:
    """Parse leading markers from a result body, return the residue + flags.

    Markers may chain — e.g. ``[file: /tmp/a.png][file: /tmp/b.png]
    your report is ready``. Parsing stops at the first non-marker char.
    """
    parsed = ResultBody()
    remaining = body or ""
    while True:
        m = _MARKER_RE.match(remaining)
        if not m:
            break
        name = m.group("name").lower()
        arg = (m.group("arg") or "").strip()
        if name == DEDUPED_MARKER:
            parsed.deduped_with = arg or "unknown"
        elif name == NO_SEND_MARKER:
            parsed.no_send = True
        elif name == REPLIED_MARKER:
            parsed.already_replied = True
        elif name in FILE_MARKER_PREFIXES:
            if arg:
                parsed.attachments.append(arg)
        else:
            parsed.unknown_markers.append((name, arg))
        remaining = remaining[m.end() :]
    parsed.text = remaining.lstrip("\n")
    return parsed
