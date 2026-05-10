"""Sanitize text for TTS synthesis."""

from __future__ import annotations

import re


def clean_for_tts(text: str) -> str:
    """Strip markdown and citation artifacts before speaking.

    Handles:
    - Citation sections appended by _append_citations (Local/Web citations)
    - Fenced code blocks
    - Inline code
    - Markdown links  → plain text
    - Bare URLs       → omitted
    - Citation markers [1], [^2]
    - Bold/italic     → unwrapped
    - Headers         → plain text
    - Bullet / numbered list markers → plain text
    - Horizontal rules → omitted
    - Paragraph breaks → natural pause ('. ')
    - Single newlines  → space
    """
    if not text:
        return ""

    # 1. Strip citation sections (always at end, from _append_citations).
    text = re.sub(
        r"\n+(?:Local|Web) citations:.*$",
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )

    # 1b. Strip token usage footers (e.g. "tokens: ~13,704 in / ~492 out").
    text = re.sub(
        r"\n*tokens:\s*~?[\d,]+\s*in\s*/\s*~?[\d,]+\s*out\s*$", "", text, flags=re.IGNORECASE
    )

    # 2. Remove fenced code blocks entirely.
    text = re.sub(r"```[\s\S]*?```", "", text)

    # 3. Inline code → bare text.
    text = re.sub(r"`([^`]*)`", r"\1", text)

    # 4. Markdown links where display text is a file path → omit entirely.
    text = re.sub(r"\[/?(?:opt|home|usr|tmp|var|etc)/[^\]]*\]\([^)]*\)", "", text)

    # 4b. Markdown links → display text only (for non-path links).
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)

    # 5. Bare URLs → omit.
    text = re.sub(r"https?://\S+", "", text)

    # 5b. File paths (absolute) → omit.
    text = re.sub(r"/?(?:opt|home|usr|tmp|var|etc)/\S+", "", text)

    # 6. Citation markers [1], [^2], [ref], etc. → omit.
    text = re.sub(r"\[\^?[\w\d]+\]", "", text)

    # 7. Bold + italic (order matters: longer patterns first).
    text = re.sub(r"\*\*\*(.+?)\*\*\*", r"\1", text)
    text = re.sub(r"___(.+?)___", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"_(.+?)_", r"\1", text)

    # 8. ATX headers → plain text (strip leading #+ and space).
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)

    # 9. Horizontal rules → omit.
    text = re.sub(r"^(?:[-*_]){3,}\s*$", "", text, flags=re.MULTILINE)

    # 10. Bullet / numbered list markers → strip (keep content).
    text = re.sub(r"^[ \t]*(?:[-*+]|\d+\.)\s+", "", text, flags=re.MULTILINE)

    # 11. Paragraph breaks (two or more newlines) → '. ' for natural pause.
    text = re.sub(r"\n{2,}", ". ", text)

    # 12. Remaining single newlines → space.
    text = re.sub(r"\n", " ", text)

    # 13. Clean up double periods that can appear after substitutions.
    text = re.sub(r"\.{2,}", ".", text)

    # 14. Collapse multiple spaces.
    text = re.sub(r" {2,}", " ", text)

    return text.strip()
