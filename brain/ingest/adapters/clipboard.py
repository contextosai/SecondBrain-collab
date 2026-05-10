"""Clipboard adapter — reads clipboard text via pbpaste (macOS) or xclip (Linux)."""

from __future__ import annotations

import re
import subprocess

from brain.ingest.models import RawCapture, SourceType, UserIntent


def read_clipboard() -> str | None:
    """Read text from the system clipboard.

    Returns None if clipboard is empty or the command is unavailable.
    """
    for cmd in [["pbpaste"], ["xclip", "-selection", "clipboard", "-o"]]:
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    return None


def _is_url(text: str) -> bool:
    """Check if text is predominantly a URL."""
    stripped = text.strip()
    return bool(re.match(r"^https?://\S+$", stripped))


def capture_from_clipboard(
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    project: str | None = None,
) -> RawCapture:
    """Read clipboard and create a RawCapture."""
    text = read_clipboard()
    if not text or not text.strip():
        raise ValueError("Clipboard is empty or unavailable.")

    source_type = SourceType.CLIPBOARD
    intent = UserIntent.REFERENCE if _is_url(text) else UserIntent.NOTE

    cap = RawCapture(
        source_type=source_type,
        source_ref="clipboard",
        title_hint=title,
        raw_text=text,
        tags=tags or [],
        project_hint=project,
        user_intent=intent,
    )
    cap.compute_checksum()
    return cap
