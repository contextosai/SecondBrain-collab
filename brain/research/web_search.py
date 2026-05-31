"""Pluggable web search adapter for deep research.

Two backends, chosen automatically by `WebSearcher.resolve_default()`:

1. ``ADKBackend`` — wraps :class:`brain.web.ADKSearchClient` (Gemini grounded
   search). Used when a Gemini API key is configured and ``google-adk`` is
   installed.
2. ``DuckDuckGoBackend`` — scrapes the DuckDuckGo HTML endpoint. No API key
   required; intentionally simple and best-effort.

Both backends return a list of :class:`SearchHit`. Callers (``DeepResearchBuilder``)
fetch full page content separately via the platform's ``web_fetch`` tool, so
this layer only needs to produce a deduped list of URLs + titles + snippets.
"""

from __future__ import annotations

import html
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

logger = logging.getLogger(__name__)


@dataclass
class SearchHit:
    """One search result row."""

    url: str
    title: str = ""
    snippet: str = ""
    source: str = ""  # which backend produced it


class WebSearchBackend(Protocol):
    name: str

    def search(self, query: str, *, max_results: int = 8) -> list[SearchHit]: ...


@dataclass
class DuckDuckGoBackend:
    """DuckDuckGo HTML endpoint scraper.

    Uses the unauthenticated `https://html.duckduckgo.com/html/` endpoint.
    Intentionally minimal: regex-parses the result list and returns at most
    `max_results` hits. No JavaScript, no API key, fails open with an empty
    list on any error.
    """

    name: str = "duckduckgo"
    timeout_s: int = 12
    user_agent: str = "SecondBrain/1.0 (+local-first-research)"

    _RESULT_RE = re.compile(
        r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>'
        r'.*?<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    _TAG_RE = re.compile(r"<[^>]+>")

    def search(self, query: str, *, max_results: int = 8) -> list[SearchHit]:
        params = urllib.parse.urlencode({"q": query, "kl": "us-en"})
        url = f"https://html.duckduckgo.com/html/?{params}"
        try:
            from brain.kernel.network_policy import guarded_urlopen

            req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
            with guarded_urlopen(req, timeout=self.timeout_s) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:  # network / parse / blocked
            logger.warning("duckduckgo search failed for %r: %s", query, exc)
            return []

        hits: list[SearchHit] = []
        for raw_url, raw_title, raw_snippet in self._RESULT_RE.findall(body):
            real_url = _unwrap_ddg_redirect(raw_url)
            if not real_url.startswith(("http://", "https://")):
                continue
            hits.append(
                SearchHit(
                    url=real_url,
                    title=html.unescape(self._TAG_RE.sub("", raw_title)).strip(),
                    snippet=html.unescape(self._TAG_RE.sub("", raw_snippet)).strip(),
                    source=self.name,
                )
            )
            if len(hits) >= max_results:
                break
        return hits


def _unwrap_ddg_redirect(href: str) -> str:
    """DDG wraps result links as `/l/?uddg=<urlencoded>`; unwrap them."""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlparse(href)
    if parsed.path.endswith("/l/") or "uddg=" in parsed.query:
        q = urllib.parse.parse_qs(parsed.query)
        target = q.get("uddg", [""])[0]
        if target:
            return urllib.parse.unquote(target)
    return href


@dataclass
class ADKBackend:
    """Wraps :class:`brain.web.ADKSearchClient` for grounded Gemini search."""

    name: str = "adk_google_search"
    model: str = "gemini-2.0-flash"

    def search(self, query: str, *, max_results: int = 8) -> list[SearchHit]:
        from brain.web import ADKSearchClient, WebSearchUnavailableError

        client = ADKSearchClient(model=self.model)
        available, _reason = client.is_available()
        if not available:
            return []
        try:
            result = client.search(query)
        except WebSearchUnavailableError as exc:
            logger.warning("ADK search unavailable for %r: %s", query, exc)
            return []
        except Exception as exc:  # ADK internals
            logger.warning("ADK search failed for %r: %s", query, exc)
            return []
        hits: list[SearchHit] = []
        for src in (result.sources or [])[:max_results]:
            hits.append(
                SearchHit(
                    url=src.get("url", ""),
                    title=src.get("title") or src.get("url", ""),
                    snippet=src.get("snippet", ""),
                    source=self.name,
                )
            )
        return hits


@dataclass
class WebSearcher:
    """Multi-backend orchestrator. Tries backends in order, dedups by URL."""

    backends: list[WebSearchBackend] = field(default_factory=list)

    @classmethod
    def resolve_default(cls) -> WebSearcher:
        """Build a searcher using whichever backends are available.

        ADK first (richer grounded answers when a Gemini key is set), then
        DuckDuckGo as the always-available fallback.
        """
        backends: list[WebSearchBackend] = []
        try:
            from brain.web import ADKSearchClient

            available, _ = ADKSearchClient().is_available()
            if available:
                backends.append(ADKBackend())
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        backends.append(DuckDuckGoBackend())
        return cls(backends=backends)

    def search(self, query: str, *, max_results: int = 8) -> list[SearchHit]:
        seen: set[str] = set()
        out: list[SearchHit] = []
        for backend in self.backends:
            try:
                hits = backend.search(query, max_results=max_results)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("backend %s failed for %r: %s", backend.name, query, exc)
                continue
            for hit in hits:
                if not hit.url or hit.url in seen:
                    continue
                seen.add(hit.url)
                out.append(hit)
                if len(out) >= max_results:
                    return out
            if out:
                # Stop after the first backend that produced anything useful.
                return out
        return out

    def search_many(
        self, queries: list[str], *, max_per_query: int = 5, max_total: int = 20
    ) -> list[SearchHit]:
        """Run several queries and merge results, deduped by URL."""
        seen: set[str] = set()
        out: list[SearchHit] = []
        for q in queries:
            for hit in self.search(q, max_results=max_per_query):
                if hit.url in seen:
                    continue
                seen.add(hit.url)
                out.append(hit)
                if len(out) >= max_total:
                    return out
        return out
