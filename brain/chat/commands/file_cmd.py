"""The /file slash command — attach any file to the chat context.

Usage:
  /file <path>                 — attach file; context prepended to next message
  /file <path> <question...>  — attach file and set pending question

Supported file types:
  • CSV, TSV, Excel, JSON, JSONL  — auto-profiled; sample rows shown
  • PNG, JPG, GIF, WebP           — vision analysis (requires Anthropic/OpenAI)
  • PDF                           — text extracted
  • MD, TXT, PY, …               — raw content

Drag-drop shortcut: in your terminal, drag a file into the window.
The pasted path is auto-detected as a file attachment.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import CommandContext


class FileCommand:
    name = "file"
    aliases: tuple[str, ...] = ("attach", "f")
    help_text = "/file <path> [question...]  — attach a file as chat context"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.chat.file_handler import process_file

        if len(tokens) < 2:
            ctx.console.print(
                "[bold]Usage:[/bold] /file [cyan]<path>[/cyan] [dim][question...][/dim]\n"
                "  Attach a file so the LLM can see its contents.\n"
                "  Supported: CSV, TSV, Excel, JSON, JSONL, PDF, images (PNG/JPG/GIF/WebP), text files."  # noqa: E501
            )
            return False

        raw_path = tokens[1]
        question = " ".join(tokens[2:]) if len(tokens) > 2 else ""

        path = _resolve_path(raw_path)
        if path is None:
            ctx.console.print(f"[red]File not found:[/red] {raw_path}")
            return False

        with ctx.console.status(f"[dim]Loading {path.name}…[/dim]"):
            attachment = process_file(path, question=question)

        if attachment.error:
            ctx.console.print(f"[yellow]⚠  {attachment.summary_line}[/yellow]")
        else:
            ctx.console.print(f"[green]✓  {attachment.summary_line}[/green]")

        # Store in state for next turn
        if not hasattr(state, "pending_file_context"):
            state.pending_file_context = []
        state.pending_file_context.append(attachment.context_text)

        if question:
            # Also store the question to pre-fill
            if not hasattr(state, "pending_file_question"):
                state.pending_file_question = None
            state.pending_file_question = question
            ctx.console.print(
                f"[dim]Context attached. Pending question: {question!r}[/dim]\n"
                "[dim]Press Enter or type your question to send.[/dim]"
            )
        else:
            ctx.console.print(
                "[dim]File context attached. Type your question to ask about it.[/dim]"
            )

        return False


def _resolve_path(raw: str) -> Path | None:
    """Resolve a raw path string to an existing file."""
    # Strip shell escaping and quotes
    import re

    raw = raw.strip()
    raw = re.sub(r"\\(?=\s)", "", raw)
    if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
        raw = raw[1:-1]

    p = Path(raw).expanduser()
    if p.exists() and p.is_file():
        return p
    p2 = Path.cwd() / raw
    if p2.exists() and p2.is_file():
        return p2
    return None
