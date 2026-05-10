"""Adapter for text captured via CLI arguments, stdin, or file paths."""

from __future__ import annotations

import sys
from pathlib import Path

from brain.ingest.models import RawCapture, SourceType, UserIntent


def capture_from_text(
    text: str,
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    project: str | None = None,
    people: list[str] | None = None,
    intent: UserIntent = UserIntent.NOTE,
) -> RawCapture:
    """Create a RawCapture from inline text."""
    cap = RawCapture(
        source_type=SourceType.CLI_TEXT,
        source_ref="cli",
        title_hint=title,
        raw_text=text,
        tags=tags or [],
        project_hint=project,
        people_hint=people or [],
        user_intent=intent,
    )
    cap.compute_checksum()
    return cap


def capture_from_stdin(
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    project: str | None = None,
    people: list[str] | None = None,
    intent: UserIntent = UserIntent.NOTE,
) -> RawCapture:
    """Read stdin and create a RawCapture."""
    text = sys.stdin.read()
    if not text.strip():
        raise ValueError("No input received from stdin.")
    cap = RawCapture(
        source_type=SourceType.STDIN,
        source_ref="stdin",
        title_hint=title,
        raw_text=text,
        tags=tags or [],
        project_hint=project,
        people_hint=people or [],
        user_intent=intent,
    )
    cap.compute_checksum()
    return cap


def capture_from_file(
    path: Path,
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    project: str | None = None,
    people: list[str] | None = None,
    intent: UserIntent = UserIntent.NOTE,
) -> RawCapture:
    """Read a text/markdown file and create a RawCapture."""
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"File not found: {resolved}")

    text = resolved.read_text(encoding="utf-8", errors="replace")
    suffix = resolved.suffix.lower()
    mime_map = {
        ".md": "text/markdown",
        ".txt": "text/plain",
        ".html": "text/html",
        ".htm": "text/html",
    }

    cap = RawCapture(
        source_type=SourceType.FILE,
        source_ref=str(resolved),
        title_hint=title or resolved.stem.replace("_", " ").replace("-", " "),
        raw_text=text,
        mime_type=mime_map.get(suffix, "text/plain"),
        tags=tags or [],
        project_hint=project,
        people_hint=people or [],
        user_intent=intent,
        metadata={"original_filename": resolved.name},
    )
    cap.compute_checksum()
    return cap
