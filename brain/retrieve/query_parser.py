"""Query filter DSL parser for inline retrieval scoping.

Supported syntax:
    dt>"2026-01-01"         Date range (after)
    dt<"2026-03-01"         Date range (before)
    dt>"last week"          Relative date via dateutil
    file:"*.md"             Glob on source path
    file:"meetings/"        Prefix on source path (exact path component)
    tag:travel              Metadata tag filter
    -"exclude term"         Hard exclude from candidates (whole-word)
    +"require term"         Must-contain filter (whole-word)

Filters are extracted from the raw query, leaving the remaining natural-language
text as the actual search query for vector/keyword backends.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fnmatch import fnmatch
from typing import TYPE_CHECKING

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from brain.retrieve.hybrid import SearchResult


@dataclass
class DateFilter:
    """Filter by document date metadata."""

    after: datetime | None = None
    before: datetime | None = None


@dataclass
class FileFilter:
    """Filter by source path glob or prefix."""

    pattern: str = ""


@dataclass
class TagFilter:
    """Filter by metadata tag."""

    tag: str = ""


@dataclass
class TermFilter:
    """Hard include (+) or exclude (-) a term."""

    term: str = ""
    exclude: bool = False


@dataclass
class ParsedQuery:
    """Result of parsing a raw query string."""

    text: str = ""
    date_filters: list[DateFilter] = field(default_factory=list)
    file_filters: list[FileFilter] = field(default_factory=list)
    tag_filters: list[TagFilter] = field(default_factory=list)
    term_filters: list[TermFilter] = field(default_factory=list)

    @property
    def has_filters(self) -> bool:
        return bool(self.date_filters or self.file_filters or self.tag_filters or self.term_filters)


_DT_PATTERN = re.compile(r'dt\s*([<>])\s*"([^"]+)"')
_FILE_PATTERN = re.compile(r'file:\s*"([^"]+)"')
_TAG_PATTERN = re.compile(r"tag:(\S+)")
_EXCLUDE_PATTERN = re.compile(r'-"([^"]+)"')
_INCLUDE_PATTERN = re.compile(r'\+"([^"]+)"')

_RELATIVE_DATE_MAP = {
    "today": lambda: datetime.now().replace(hour=0, minute=0, second=0, microsecond=0),
    "yesterday": lambda: (
        datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    ),
    "last week": lambda: (
        datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(weeks=1)
    ),
    "last month": lambda: (
        datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=30)
    ),
    "last year": lambda: (
        datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=365)
    ),
}


def _parse_date(raw: str) -> datetime | None:
    """Parse an absolute or relative date string."""
    lowered = raw.strip().lower()
    if lowered in _RELATIVE_DATE_MAP:
        return _RELATIVE_DATE_MAP[lowered]()
    try:
        from dateutil.parser import parse as dateutil_parse

        return dateutil_parse(raw)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt)
        except ValueError:
            continue
    return None


def parse_query(raw: str) -> ParsedQuery:
    """Parse a raw query string into text + structured filters."""
    text = raw
    parsed = ParsedQuery()

    for match in _DT_PATTERN.finditer(raw):
        op, value = match.group(1), match.group(2)
        dt = _parse_date(value)
        if dt is not None:
            df = DateFilter()
            if op == ">":
                df.after = dt
            else:
                df.before = dt
            parsed.date_filters.append(df)
        else:
            logger.warning("Unrecognised date value in query filter: %r — ignoring", value)
        text = text.replace(match.group(0), "")

    for match in _FILE_PATTERN.finditer(raw):
        parsed.file_filters.append(FileFilter(pattern=match.group(1)))
        text = text.replace(match.group(0), "")

    for match in _TAG_PATTERN.finditer(raw):
        parsed.tag_filters.append(TagFilter(tag=match.group(1)))
        text = text.replace(match.group(0), "")

    for match in _EXCLUDE_PATTERN.finditer(raw):
        parsed.term_filters.append(TermFilter(term=match.group(1), exclude=True))
        text = text.replace(match.group(0), "")

    for match in _INCLUDE_PATTERN.finditer(raw):
        parsed.term_filters.append(TermFilter(term=match.group(1), exclude=False))
        text = text.replace(match.group(0), "")

    parsed.text = " ".join(text.split()).strip()
    return parsed


def apply_filters(
    parsed: ParsedQuery,
    candidates: list["SearchResult"],
) -> list["SearchResult"]:
    """Apply parsed filters as post-retrieval predicates on candidate chunks."""
    if not parsed.has_filters:
        return candidates

    filtered: list["SearchResult"] = []
    for candidate in candidates:
        if not _passes_date_filters(candidate, parsed.date_filters):
            continue
        if not _passes_file_filters(candidate, parsed.file_filters):
            continue
        if not _passes_tag_filters(candidate, parsed.tag_filters):
            continue
        if not _passes_term_filters(candidate, parsed.term_filters):
            continue
        filtered.append(candidate)
    return filtered


def _passes_date_filters(candidate: "SearchResult", filters: list[DateFilter]) -> bool:
    if not filters:
        return True
    source = getattr(candidate, "source_path", "") or ""
    content = getattr(candidate, "content", "") or ""
    date_strings = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", f"{source} {content}")
    if not date_strings:
        # No date found in document — let it pass (can't reject what we can't read)
        return True
    # Pass if ANY extracted date satisfies ALL filters
    for ds in date_strings:
        try:
            doc_dt = datetime.strptime(ds, "%Y-%m-%d")
        except ValueError:
            continue
        passes_all = True
        for f in filters:
            if f.after and doc_dt < f.after:
                passes_all = False
                break
            if f.before and doc_dt > f.before:
                passes_all = False
                break
        if passes_all:
            return True
    return False


def _passes_file_filters(candidate: "SearchResult", filters: list[FileFilter]) -> bool:
    if not filters:
        return True
    source = getattr(candidate, "source_path", "") or ""
    # Normalise to forward-slash parts for consistent matching
    parts = source.replace("\\", "/").split("/")
    for f in filters:
        if f.pattern.endswith("/"):
            # Directory prefix: match exact path component, not arbitrary substring
            prefix = f.pattern.rstrip("/")
            if prefix in parts:
                return True
        elif fnmatch(source, f"*{f.pattern}") or fnmatch(parts[-1], f.pattern):
            return True
    return False


def _passes_tag_filters(candidate: "SearchResult", filters: list[TagFilter]) -> bool:
    if not filters:
        return True
    content = getattr(candidate, "content", "") or ""
    heading = getattr(candidate, "heading", "") or ""
    text = f"{content} {heading}".lower()
    for f in filters:
        if f.tag.lower() in text:
            return True
    return False


def _passes_term_filters(candidate: "SearchResult", filters: list[TermFilter]) -> bool:
    if not filters:
        return True
    content_lower = (getattr(candidate, "content", "") or "").lower()
    for f in filters:
        pattern = re.compile(rf"\b{re.escape(f.term.lower())}\b")
        matched = bool(pattern.search(content_lower))
        if f.exclude and matched:
            return False
        if not f.exclude and not matched:
            return False
    return True
