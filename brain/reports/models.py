"""Report data models — Section, TableBlock, Report."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class TableBlock:
    """A markdown/HTML-renderable table."""

    headers: list[str]
    rows: list[list[str]]
    caption: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"headers": self.headers, "rows": self.rows, "caption": self.caption}


@dataclass
class Section:
    """A named section of a report, optionally with a table and caveats."""

    title: str
    body: str
    table: TableBlock | None = None
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "body": self.body,
            "table": self.table.to_dict() if self.table else None,
            "caveats": self.caveats,
        }


@dataclass
class Report:
    """A structured stakeholder report."""

    title: str
    summary: str
    sections: list[Section] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    generated_at: str = ""
    source: str = ""
    author: str = "SecondBrain"

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "summary": self.summary,
            "sections": [s.to_dict() for s in self.sections],
            "caveats": self.caveats,
            "generated_at": self.generated_at,
            "source": self.source,
            "author": self.author,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)
