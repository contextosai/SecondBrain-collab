"""Token-scored command routing.

Scores a user query against a registry of commands/tools using TF-IDF-style
token overlap. No LLM required — pure string matching.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


def _tokenize(text: str) -> list[str]:
    """Split text into lowercase alphanumeric tokens."""
    return [t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) > 1]


@dataclass(frozen=True)
class CommandEntry:
    name: str  # e.g. "sb boot run"
    description: str  # human description
    category: str = ""  # e.g. "cli", "kernel"
    kind: str = "command"  # "command" or "tool"


@dataclass(frozen=True)
class ScoredMatch:
    entry: CommandEntry
    score: float  # 0.0–1.0
    matched_tokens: tuple[str, ...]


@dataclass
class RouteResult:
    query: str
    matches: list[ScoredMatch]  # sorted by score desc

    @property
    def top(self) -> ScoredMatch | None:
        return self.matches[0] if self.matches else None

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "matches": [
                {
                    "name": m.entry.name,
                    "score": round(m.score, 3),
                    "description": m.entry.description,
                    "matched_tokens": list(m.matched_tokens),
                }
                for m in self.matches
            ],
        }


class CommandScorer:
    """Score user queries against a registry of CommandEntry items."""

    def __init__(self, entries: list[CommandEntry]) -> None:
        self._entries = entries

    def score(self, query: str, *, limit: int = 5) -> RouteResult:
        """Return top-N matches for query, sorted by score descending."""
        query_tokens = set(_tokenize(query))
        if not query_tokens:
            return RouteResult(query=query, matches=[])

        scored: list[ScoredMatch] = []
        for entry in self._entries:
            # Combine name + description + category for scoring surface
            surface_tokens = set(
                _tokenize(entry.name) + _tokenize(entry.description) + _tokenize(entry.category)
            )
            matched = query_tokens & surface_tokens
            if not matched:
                continue
            # Jaccard-like score weighted toward name matches
            name_tokens = set(_tokenize(entry.name))
            name_overlap = len(query_tokens & name_tokens)
            desc_overlap = len(matched) - name_overlap
            # Name matches count 2x
            raw = name_overlap * 2 + desc_overlap
            denom = len(query_tokens) + len(name_tokens)
            score = raw / denom if denom else 0.0
            scored.append(
                ScoredMatch(
                    entry=entry,
                    score=score,
                    matched_tokens=tuple(sorted(matched)),
                )
            )

        scored.sort(key=lambda s: s.score, reverse=True)
        return RouteResult(query=query, matches=scored[:limit])

    @classmethod
    def from_typer_app(cls, app: Any) -> "CommandScorer":
        """Build scorer from a Typer app's registered commands."""
        entries = []
        try:
            for cmd in app.registered_commands:
                entries.append(
                    CommandEntry(
                        name=f"sb {cmd.name or ''}",
                        description=cmd.callback.__doc__ or "",
                        kind="command",
                    )
                )
            for group in app.registered_groups:
                grp_name = group.typer_instance.info.name or ""
                for sub in group.typer_instance.registered_commands:
                    entries.append(
                        CommandEntry(
                            name=f"sb {grp_name} {sub.name or ''}",
                            description=sub.callback.__doc__ or "",
                            kind="command",
                        )
                    )
        except Exception:
            pass
        return cls(entries)
