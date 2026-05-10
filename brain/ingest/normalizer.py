"""Text normalization helpers for the context refinery."""

from __future__ import annotations

import re
from collections import Counter


_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SPACE_RE = re.compile(r"[ \t]+")


def normalize_text(text: str) -> str:
    """Return a stable normalized version of raw text."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _CONTROL_RE.sub("", cleaned)
    lines = [_SPACE_RE.sub(" ", line).rstrip() for line in cleaned.split("\n")]
    return "\n".join(lines).strip()


def detect_repeated_footer_lines(text: str) -> set[str]:
    """Find repeated low-information footer/signature lines."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    tail = [line for line in lines if len(line) <= 120]
    counts = Counter(tail)
    return {line for line, count in counts.items() if count >= 2 and len(line.split()) <= 8}


def quoted_fraction(text: str) -> float:
    """Estimate the fraction of quoted/replied lines in a block."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return 0.0
    quoted = sum(
        1
        for line in lines
        if line.lstrip().startswith((">", "|"))
        or line.lower().startswith("on ")
        and "wrote:" in line.lower()
    )
    return min(1.0, quoted / max(1, len(lines)))


def boilerplate_fraction(text: str, repeated_lines: set[str]) -> float:
    """Estimate how much of the block is repeated boilerplate."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return 0.0
    boilerplate = sum(1 for line in lines if line in repeated_lines)
    return min(1.0, boilerplate / max(1, len(lines)))
