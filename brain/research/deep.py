"""Deep internet research pipeline.

Given a topic, this:

1. Asks the LLM for 4-8 diverse web search queries.
2. Runs them through :class:`WebSearcher` (ADK + DuckDuckGo).
3. Fetches each unique result URL via the platform's governed
   :meth:`LocalPlatformToolService.web_fetch`.
4. Synthesises a structured markdown report with URL-anchored citations.
5. Writes the report into the vault so the standard ingest hook picks it up
   and future ``sb ask`` / ``sb grounded answer`` queries can ground in it.

This is intentionally synchronous and best-effort: any per-URL fetch failure
is logged and skipped — the synthesis runs on whatever made it through.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.eval import generate_with_prompt
from brain.kernel.tools.local_platform import (
    LocalPlatformToolService,
    WebFetchRequest,
)
from brain.prompts import PromptStore

from .models import DeepCitation, DeepResearchReport
from .web_search import SearchHit, WebSearcher

if TYPE_CHECKING:
    from brain.providers.base import LLMProvider
    from brain.state import EventLog

logger = logging.getLogger(__name__)

_PROMPT_STORE = PromptStore(allow_overrides=False)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(text: str, *, max_len: int = 60) -> str:
    base = _SLUG_RE.sub("-", text.lower()).strip("-")
    return (base or "topic")[:max_len]


def _clean_json(text: str) -> str:
    m = _JSON_FENCE_RE.search(text)
    return (m.group(1) if m else text).strip()


def _parse_json_array(text: str) -> list[Any]:
    try:
        data = json.loads(_clean_json(text))
    except (
        json.JSONDecodeError,
        TypeError,
    ):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return []
    return data if isinstance(data, list) else []


def _parse_json_object(text: str) -> dict[str, Any]:
    try:
        data = json.loads(_clean_json(text))
    except (
        json.JSONDecodeError,
        TypeError,
    ):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {}
    return data if isinstance(data, dict) else {}


class DeepResearchBuilder:
    """Runs the deep-research pipeline end-to-end."""

    def __init__(
        self,
        provider: LLMProvider,
        event_log: EventLog,
        settings: Any,
        *,
        searcher: WebSearcher | None = None,
        platform_tools: LocalPlatformToolService | None = None,
        max_queries: int = 6,
        max_urls: int = 12,
        max_per_query: int = 5,
        per_doc_chars: int = 6000,
    ) -> None:
        self.provider = provider
        self.event_log = event_log
        self.settings = settings
        self.searcher = searcher or WebSearcher.resolve_default()
        self.platform_tools = platform_tools or LocalPlatformToolService(
            settings=settings, event_log=event_log
        )
        self.max_queries = max_queries
        self.max_urls = max_urls
        self.max_per_query = max_per_query
        self.per_doc_chars = per_doc_chars

    # ------------------------------------------------------------------ run

    def research(self, topic: str, *, slug: str | None = None) -> DeepResearchReport:
        """Run the full pipeline and return the structured report."""
        topic = topic.strip()
        if not topic:
            raise ValueError("topic must be non-empty")
        slug = _slugify(slug or topic)

        queries = self._expand_queries(topic)
        hits = self.searcher.search_many(
            queries, max_per_query=self.max_per_query, max_total=self.max_urls
        )
        backend_names = sorted({h.source for h in hits if h.source})
        citations, doc_excerpts = self._fetch_docs(hits)
        synthesis = self._synthesise(topic, queries, citations, doc_excerpts)

        report = DeepResearchReport(
            topic=topic,
            slug=slug,
            queries=queries,
            citations=citations,
            summary=synthesis.get("summary", ""),
            sections=synthesis.get("sections", []),
            open_questions=synthesis.get("open_questions", []),
            backend_names=backend_names,
            fetched_count=len(citations),
        )
        return report

    # --------------------------------------------------------------- persist

    def save_report(self, report: DeepResearchReport, output_dir: str | Path) -> Path:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        path = out / f"{date_str}-{report.slug}.md"
        path.write_text(render_report_markdown(report), encoding="utf-8")
        report.report_path = str(path)
        try:
            self.event_log.log_action(
                action_type="research_deep",
                description=f"Deep research on {report.topic}",
                input_data={
                    "topic": report.topic,
                    "queries": report.queries,
                    "backend_names": report.backend_names,
                },
                output_data={
                    "path": str(path),
                    "citation_count": len(report.citations),
                },
            )
        except Exception as exc:  # event log shouldn't block the user
            logger.debug("event log write failed: %s", exc)
        return path

    # ----------------------------------------------------------------- steps

    def _expand_queries(self, topic: str) -> list[str]:
        try:
            runtime = generate_with_prompt(
                self.provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="research.deep.queries",
                variables={"topic": topic, "max_queries": self.max_queries},
                tools=[],
                request_text=f"Generate web search queries for: {topic}",
                context_text=topic,
                callsite="research.deep.queries",
                event_log=self.event_log,
            )
            raw = _parse_json_array(runtime.result.text)
        except Exception as exc:
            logger.warning("query expansion failed, using fallback: %s", exc)
            raw = []
        cleaned: list[str] = []
        for item in raw:
            q = str(item).strip()
            if q and q not in cleaned:
                cleaned.append(q)
            if len(cleaned) >= self.max_queries:
                break
        if not cleaned:
            # Fallback: a couple of generic angles on the topic.
            cleaned = [
                topic,
                f"{topic} overview 2026",
                f"{topic} best practices",
            ][: self.max_queries]
        return cleaned

    def _fetch_docs(self, hits: list[SearchHit]) -> tuple[list[DeepCitation], list[dict[str, str]]]:
        citations: list[DeepCitation] = []
        excerpts: list[dict[str, str]] = []
        for hit in hits:
            try:
                fetched = self.platform_tools.web_fetch(
                    WebFetchRequest(
                        url=hit.url,
                        timeout_s=20,
                        max_chars=self.per_doc_chars,
                    )
                )
            except Exception as exc:
                logger.info("web_fetch skipped %s: %s", hit.url, exc)
                continue
            text = (fetched.text or "").strip()
            if not text:
                continue
            citations.append(
                DeepCitation(
                    url=fetched.canonical_url or hit.url,
                    title=fetched.title or hit.title or hit.url,
                    fetched_at=fetched.fetched_at or "",
                    char_count=len(text),
                    snippet=hit.snippet[:280],
                )
            )
            excerpts.append(
                {
                    "url": fetched.canonical_url or hit.url,
                    "title": fetched.title or hit.title or hit.url,
                    "text": text[: self.per_doc_chars],
                }
            )
        return citations, excerpts

    def _synthesise(
        self,
        topic: str,
        queries: list[str],
        citations: list[DeepCitation],
        excerpts: list[dict[str, str]],
    ) -> dict[str, Any]:
        if not excerpts:
            return {
                "summary": (
                    f"No web evidence retrieved for `{topic}`. "
                    "Searches returned no fetchable results."
                ),
                "sections": [],
                "open_questions": [
                    f"Confirm whether `{topic}` has indexable public material.",
                ],
            }
        excerpt_blocks = "\n\n---\n\n".join(
            f"[{i + 1}] {ex['title']} ({ex['url']})\n{ex['text']}" for i, ex in enumerate(excerpts)
        )
        try:
            runtime = generate_with_prompt(
                self.provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="research.deep.synthesis",
                variables={
                    "topic": topic,
                    "queries": json.dumps(queries),
                    "excerpts": excerpt_blocks,
                },
                tools=[],
                request_text=f"Synthesize web research on: {topic}",
                context_text=excerpt_blocks,
                callsite="research.deep.synthesis",
                event_log=self.event_log,
            )
            parsed = _parse_json_object(runtime.result.text)
        except Exception as exc:
            logger.warning("synthesis failed, returning skeleton: %s", exc)
            parsed = {}
        return {
            "summary": str(parsed.get("summary", "")).strip(),
            "sections": _coerce_sections(parsed.get("sections", [])),
            "open_questions": [
                str(q).strip() for q in parsed.get("open_questions", []) if str(q).strip()
            ],
        }


def _coerce_sections(value: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(value, list):
        return out
    for item in value:
        if not isinstance(item, dict):
            continue
        heading = str(item.get("heading", "")).strip()
        body = str(item.get("body", "")).strip()
        if heading or body:
            out.append({"heading": heading or "Untitled", "body": body})
    return out


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render_report_markdown(report: DeepResearchReport) -> str:
    """Render a DeepResearchReport as a vault-ready markdown note."""
    lines = [
        f"# Deep Research: {report.topic}",
        "",
        f"*Generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}*  ",
        f"*Backends: {', '.join(report.backend_names) or 'none'}*  ",
        f"*Sources fetched: {report.fetched_count}*",
        "",
        "## Summary",
        "",
        report.summary or "_No summary produced._",
        "",
    ]

    if report.sections:
        for section in report.sections:
            lines.append(f"## {section.get('heading', 'Untitled')}")
            lines.append("")
            lines.append(section.get("body", ""))
            lines.append("")

    if report.open_questions:
        lines.append("## Open Questions")
        lines.append("")
        for q in report.open_questions:
            lines.append(f"- {q}")
        lines.append("")

    if report.queries:
        lines.append("## Search Queries Used")
        lines.append("")
        for q in report.queries:
            lines.append(f"- {q}")
        lines.append("")

    lines.append("## Sources")
    lines.append("")
    for i, cite in enumerate(report.citations, 1):
        title = cite.title or cite.url
        lines.append(f"{i}. [{title}]({cite.url}) — {cite.char_count} chars")
        if cite.snippet:
            lines.append(f"   > {cite.snippet}")
    lines.append("")

    return "\n".join(lines)
