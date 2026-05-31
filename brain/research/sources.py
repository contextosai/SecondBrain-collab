"""Source fetching, normalization, and deduplication for research briefs."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from .models import SourceItem

if TYPE_CHECKING:
    pass


class SourceFetcher:
    """Fetch items from configured sources (RSS, URL, local directory)."""

    def __init__(self, *, enable_web: bool = True) -> None:
        self.enable_web = enable_web

    def fetch_all(self, sources: list[str], max_items: int = 25) -> list[SourceItem]:
        """Fetch from all sources, returning at most *max_items* total."""
        items: list[SourceItem] = []
        for src in sources:
            try:
                items.extend(self._fetch_source(src))
            except Exception:
                continue  # skip failing sources, don't crash run
            if len(items) >= max_items:
                break
        return items[:max_items]

    def _fetch_source(self, source: str) -> list[SourceItem]:
        local = Path(source)
        if local.exists():
            return self._fetch_local(local)
        if not self.enable_web:
            return []
        if _looks_like_rss(source):
            return self._fetch_rss(source)
        return self._fetch_url(source)

    # -- local ---------------------------------------------------------------

    @staticmethod
    def _fetch_local(path: Path) -> list[SourceItem]:
        items: list[SourceItem] = []
        targets = sorted(path.rglob("*.md")) if path.is_dir() else [path]
        for fp in targets[:50]:
            try:
                text = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            title = _extract_title(text) or fp.stem
            items.append(
                SourceItem(
                    title=title,
                    content=text[:5000],
                    url=str(fp),
                    source_type="local",
                    fetched_at=datetime.now(timezone.utc).isoformat(),
                )
            )
        return items

    # -- RSS -----------------------------------------------------------------

    @staticmethod
    def _fetch_rss(url: str) -> list[SourceItem]:
        """Parse an RSS/Atom feed and return SourceItems."""
        from brain.kernel.network_policy import guarded_urlopen

        try:
            with guarded_urlopen(url, timeout=15) as resp:
                xml_bytes = resp.read()
        except Exception:
            return []

        items: list[SourceItem] = []
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            return []

        # Handle RSS 2.0
        for item_el in root.iter("item"):
            title = _xml_text(item_el, "title")
            link = _xml_text(item_el, "link")
            desc = _xml_text(item_el, "description")
            items.append(
                SourceItem(
                    title=title,
                    content=_strip_tags(desc)[:5000],
                    url=link,
                    source_type="rss",
                    fetched_at=datetime.now(timezone.utc).isoformat(),
                    metadata={"feed": url},
                )
            )

        # Handle Atom
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", ns):
            title = _xml_text(entry, "atom:title", ns)
            link_el = entry.find("atom:link", ns)
            link = link_el.get("href", "") if link_el is not None else ""
            summary = _xml_text(entry, "atom:summary", ns) or _xml_text(entry, "atom:content", ns)
            items.append(
                SourceItem(
                    title=title,
                    content=_strip_tags(summary)[:5000],
                    url=link,
                    source_type="rss",
                    fetched_at=datetime.now(timezone.utc).isoformat(),
                    metadata={"feed": url},
                )
            )

        return items

    # -- Web URL -------------------------------------------------------------

    @staticmethod
    def _fetch_url(url: str) -> list[SourceItem]:
        """Fetch a single web page and extract text."""
        import urllib.request

        from brain.kernel.network_policy import guarded_urlopen

        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SecondBrain/1.0"})
            with guarded_urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="replace")
        except Exception:
            return []

        text = _strip_tags(html)[:5000]
        title = _extract_html_title(html) or urlparse(url).path.split("/")[-1] or url
        return [
            SourceItem(
                title=title,
                content=text,
                url=url,
                source_type="web",
                fetched_at=datetime.now(timezone.utc).isoformat(),
            )
        ]


# ---------------------------------------------------------------------------
# Normalization & dedup
# ---------------------------------------------------------------------------


def normalize_items(items: list[SourceItem]) -> list[SourceItem]:
    """Trim whitespace, normalize line endings, ensure titles."""
    for item in items:
        item.title = item.title.strip() or "Untitled"
        item.content = re.sub(r"\n{3,}", "\n\n", item.content.strip())
    return items


def deduplicate_items(items: list[SourceItem]) -> list[SourceItem]:
    """Remove duplicate items based on content fingerprint."""
    seen: set[str] = set()
    unique: list[SourceItem] = []
    for item in items:
        fp = item.fingerprint
        if fp not in seen:
            seen.add(fp)
            unique.append(item)
    return unique


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_TITLE_RE = re.compile(r"^#\s+(.+)", re.MULTILINE)
_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _strip_tags(html: str) -> str:
    return _TAG_RE.sub("", html)


def _extract_title(md_text: str) -> str:
    m = _TITLE_RE.search(md_text)
    return m.group(1).strip() if m else ""


def _extract_html_title(html: str) -> str:
    m = _HTML_TITLE_RE.search(html)
    return m.group(1).strip() if m else ""


def _xml_text(parent: ET.Element, tag: str, ns: dict[str, str] | None = None) -> str:
    el = parent.find(tag, ns) if ns else parent.find(tag)
    return (el.text or "").strip() if el is not None else ""


def _looks_like_rss(url: str) -> bool:
    parsed = urlparse(url)
    path_lower = parsed.path.lower()
    return any(
        k in path_lower or k in parsed.query.lower() for k in ("rss", "feed", "atom", ".xml")
    )
