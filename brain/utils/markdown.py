"""Finding the headings of a markdown text."""

from __future__ import annotations

import re
from dataclasses import dataclass

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")


@dataclass(frozen=True)
class Heading:
    line: int  # 0-based
    level: int
    title: str


def find_headings(lines: list[str]) -> list[Heading]:
    """Return the headings in *lines*, leaving out comments in code blocks.

    ``# install`` in a shell snippet is not a heading. Read as one, it ended the
    section and made a new one named "install", so the snippet and the text about it
    were stored apart.
    """
    in_code = _lines_in_code(lines)
    return [
        Heading(number, len(match.group(1)), match.group(2).strip())
        for number, line in enumerate(lines)
        if number not in in_code and (match := _HEADING_RE.match(line))
    ]


def _lines_in_code(lines: list[str]) -> set[int]:
    inside: set[int] = set()
    start: int | None = None
    fence = ""
    for number, line in enumerate(lines):
        if not (match := _FENCE_RE.match(line)):
            continue
        marks, rest = match.group(1), match.group(2).strip()
        if start is None:
            if not (marks[0] == "`" and "`" in rest):  # ```code``` on one line opens nothing
                start, fence = number, marks
        elif marks[0] == fence[0] and len(marks) >= len(fence) and not rest:
            inside.update(range(start, number + 1))
            start = None
    # A block that is never closed is taken for a typo. Honouring it to the end of the
    # note would hide every heading after it.
    return inside
