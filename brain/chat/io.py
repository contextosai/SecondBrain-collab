"""Chat I/O abstraction for text and voice front-ends."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from rich.console import Console

from brain.agent.callbacks import AgentCallbacks

# ---------------------------------------------------------------------------
# Paste detection
# ---------------------------------------------------------------------------

_PASTE_LINE_THRESHOLD = 4  # pastes with more lines than this get collapsed
_PASTE_PLACEHOLDER_RE = re.compile(r"\[\[sb-paste:(\d+)(?: [^\]]*)?\]\]")


@dataclass
class PastedBlock:
    """A single stored paste."""

    number: int
    text: str
    line_count: int
    preview: str  # first line, truncated


@dataclass
class PasteTracker:
    """Tracks large pasted text blocks, Claude-Code style.

    When user input contains many lines it is stored as a numbered paste
    reference and the REPL displays a compact summary instead of flooding the
    terminal.  The full text is still sent to the LLM.
    """

    threshold: int = _PASTE_LINE_THRESHOLD
    pastes: list[PastedBlock] = field(default_factory=list)
    _counter: int = 0

    def detect(self, text: str) -> PastedBlock | None:
        """If *text* looks like a large paste, store it and return the block."""
        lines = text.splitlines()
        if len(lines) <= self.threshold:
            return None
        self._counter += 1
        preview = lines[0][:120] + ("…" if len(lines[0]) > 120 else "")
        block = PastedBlock(
            number=self._counter,
            text=text,
            line_count=len(lines),
            preview=preview,
        )
        self.pastes.append(block)
        return block

    def get(self, number: int) -> PastedBlock | None:
        """Retrieve a stored paste by its number."""
        for p in self.pastes:
            if p.number == number:
                return p
        return None

    def summary_line(self, block: PastedBlock) -> str:
        """Return the one-line summary shown to the user."""
        return f"pasted #{block.number}  <{block.line_count} lines>  {block.preview}"

    def placeholder(self, block: PastedBlock) -> str:
        """Return the compact placeholder inserted into the visible buffer."""
        return f"[[sb-paste:{block.number} lines={block.line_count}]]"

    def collapse_for_buffer(self, text: str) -> str:
        """Return visible buffer text for pasted input."""
        block = self.detect(text)
        if block is None:
            return text
        return self.placeholder(block)

    def expand_placeholders(self, text: str) -> str:
        """Replace visible placeholders with their original stored paste text."""

        def _replace(match: re.Match[str]) -> str:
            number = int(match.group(1))
            block = self.get(number)
            return block.text if block is not None else match.group(0)

        return _PASTE_PLACEHOLDER_RE.sub(_replace, text)


class ChatIO(Protocol):
    """Interface between ChatRepl and concrete user I/O implementations."""

    @property
    def supports_prompt_session(self) -> bool:
        """Whether this IO supports prompt_toolkit sessions."""
        ...

    def read_user_input(self, prompt: str, *, pt_session: Any | None = None) -> str:
        """Read one user turn."""
        ...

    def render_assistant_delta(self, delta: str) -> None:
        """Render an assistant streaming delta."""
        ...

    def render_assistant_final(self, text: str, *, streamed: bool) -> None:
        """Render assistant final text."""
        ...

    def build_callbacks(self) -> AgentCallbacks | None:
        """Return optional callbacks object to receive stream events."""
        ...

    def close(self) -> None:
        """Release resources before REPL exits."""
        ...


class TextChatIO:
    """Default terminal text I/O."""

    def __init__(self, console: Console):
        self.console = console

    @property
    def supports_prompt_session(self) -> bool:
        return True

    def read_user_input(self, prompt: str, *, pt_session: Any | None = None) -> str:
        if pt_session is not None:
            return pt_session.prompt(prompt)
        return self.console.input("[bold blue]you>[/bold blue] ")

    def render_assistant_delta(self, delta: str) -> None:
        _ = delta

    def render_assistant_final(self, text: str, *, streamed: bool) -> None:
        if streamed:
            self.console.print("")
            return
        self.console.print(f"[bold green]assistant>[/bold green] {text}")

    def build_callbacks(self) -> AgentCallbacks | None:
        return None

    def close(self) -> None:
        return None
