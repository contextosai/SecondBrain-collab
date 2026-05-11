"""WikiLinter — health checks and bounded self-healing for the wiki."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from brain.providers.base import LLMProvider

from .index import WikiIndex
from .models import WikiLintIssue, WikiLintResult, WikiPage, WikiPageType
from .prompts import GENERATE_STUB_PAGE, LINT_WIKI, PLAN_WIKI_REPAIRS, WIKI_SYSTEM
from .service import WikiService

# Max pages to sample for LLM lint analysis
_MAX_SAMPLE_PAGES = 10
# Max chars per page in the LLM sample
_MAX_PAGE_CHARS = 2_000


class WikiLinter:
    """Analyses the wiki for structural and content issues."""

    def __init__(
        self,
        service: WikiService,
        index: WikiIndex,
        provider: LLMProvider | None = None,
    ) -> None:
        self._svc = service
        self._idx = index
        self._provider = provider

    def lint(self, auto_fix: bool = False) -> WikiLintResult:
        """Run all lint checks and optionally apply safe repairs."""
        result, context = self._lint_once(write_log=not auto_fix)
        if not auto_fix:
            return result

        repair_actions = self._apply_safe_repairs(context)
        if repair_actions:
            pages = list(self._svc.all_pages())
            self._idx.rebuild(pages)
        refreshed, _ = self._lint_once(write_log=False)
        refreshed.repair_actions = repair_actions
        self._idx.append_log(
            "lint-repair",
            f"{refreshed.total_pages} pages checked",
            extra_lines=[
                f"- Repairs applied: {len(repair_actions)}",
                *[f"- {action}" for action in repair_actions[:10]],
                f"- Remaining issues: {len(refreshed.issues)}",
            ],
        )
        return refreshed

    def _lint_once(self, *, write_log: bool) -> tuple[WikiLintResult, dict[str, Any]]:
        pages = list(self._svc.all_pages())
        total = len(pages)

        issues: list[WikiLintIssue] = []
        orphan_pages: list[str] = []
        missing_concept_pages: list[str] = []
        contradiction_hints: list[str] = []
        suggestions: list[str] = []
        stale_pages: list[str] = []
        low_confidence_pages: list[str] = []
        superseded_pages: list[str] = []
        now = datetime.now(tz=timezone.utc)

        if total == 0:
            result = WikiLintResult(
                issues=[
                    WikiLintIssue(
                        severity="info",
                        kind="empty",
                        detail="Wiki is empty — run `sb wiki ingest` to get started.",
                    )
                ],
                total_pages=0,
                healthy=True,
            )
            return result, {"pages": pages}

        page_by_slug = {p.slug: p for p in pages}
        inbound: dict[str, int] = {p.slug: 0 for p in pages}
        missing_mentions: dict[str, dict[str, Any]] = {}

        for page in pages:
            for link in re.findall(r"\[\[([^\]]+)\]\]", page.body):
                target_slug = self._svc.slugify(link)
                if target_slug in inbound:
                    inbound[target_slug] += 1
                else:
                    bucket = missing_mentions.setdefault(
                        target_slug,
                        {"title": link.strip(), "mentions": []},
                    )
                    bucket["mentions"].append(page.slug)

        for page in pages:
            if inbound[page.slug] == 0 and page.page_type not in (
                WikiPageType.SOURCE,
                WikiPageType.ANSWER,
            ):
                orphan_pages.append(page.slug)
                issues.append(
                    WikiLintIssue(
                        severity="warning",
                        kind="orphan",
                        page=page.slug,
                        detail=f"'{page.title}' has no inbound wikilinks.",
                    )
                )

        for missing_slug, data in missing_mentions.items():
            missing_concept_pages.append(missing_slug)
            issues.append(
                WikiLintIssue(
                    severity="info",
                    kind="missing_page",
                    detail=(
                        f"[[{data['title']}]] is linked from {len(data['mentions'])} page(s) "
                        "but has no page."
                    ),
                )
            )

        for page in pages:
            if page.page_type == WikiPageType.SOURCE:
                links = re.findall(r"\[\[([^\]]+)\]\]", page.body)
                if not links:
                    issues.append(
                        WikiLintIssue(
                            severity="info",
                            kind="gap",
                            page=page.slug,
                            detail=(
                                f"Source page '{page.title}' has no wikilinks — "
                                "consider running ingest again."
                            ),
                        )
                    )

        for page in pages:
            effective_confidence = page.effective_confidence(now)
            if effective_confidence < 0.45:
                low_confidence_pages.append(page.slug)
                issues.append(
                    WikiLintIssue(
                        severity="info",
                        kind="low_confidence",
                        page=page.slug,
                        detail=(
                            f"'{page.title}' has low confidence ({effective_confidence:.2f}); "
                            "reinforce it with newer or additional sources."
                        ),
                    )
                )
            if page.is_stale(now):
                stale_pages.append(page.slug)
                issues.append(
                    WikiLintIssue(
                        severity="info",
                        kind="stale",
                        page=page.slug,
                        detail=(
                            f"'{page.title}' has not been accessed or refreshed within "
                            f"{page.retention_days} days."
                        ),
                    )
                )
            if page.is_superseded():
                superseded_pages.append(page.slug)
                issues.append(
                    WikiLintIssue(
                        severity="info",
                        kind="superseded",
                        page=page.slug,
                        detail=(
                            f"'{page.title}' is superseded by {', '.join(page.superseded_by)} "
                            "and should be deprioritised in new synthesis."
                        ),
                    )
                )

        try:
            from .graph import WikiGraph

            wg = WikiGraph(self._svc)
            G = wg.build()
            if G.number_of_nodes() >= 4:
                communities = wg.communities(G)
                thin = [(cid, slugs) for cid, slugs in communities.items() if len(slugs) < 3]
                for _, slugs in thin:
                    labels = [G.nodes[s].get("label", s) for s in slugs if s in G]
                    issues.append(
                        WikiLintIssue(
                            severity="info",
                            kind="thin_community",
                            detail=(
                                f"Community cluster contains only {len(slugs)} page(s): "
                                f"{', '.join(labels)} — consider adding more related pages or merging."  # noqa: E501
                            ),
                        )
                    )

                isolated_graph = [s for s in G.nodes() if G.degree(s) == 0]
                for slug in isolated_graph:
                    if slug not in orphan_pages:
                        label = G.nodes[slug].get("label", slug)
                        issues.append(
                            WikiLintIssue(
                                severity="info",
                                kind="isolated",
                                page=slug,
                                detail=f"'{label}' has no wikilinks, shared tags, or shared sources.",  # noqa: E501
                            )
                        )
        except Exception:
            pass

        if self._provider and total > 0:
            sample = pages[:_MAX_SAMPLE_PAGES]
            sample_text = "\n\n---\n\n".join(
                f"### {p.title} ({p.page_type.value})\n\n{p.body[:_MAX_PAGE_CHARS]}" for p in sample
            )
            index_text = self._idx.read_index()[:4_000]
            prompt = LINT_WIKI.format(index_content=index_text, sample_pages=sample_text)
            try:
                result = self._provider.generate(
                    messages=[{"role": "user", "content": WIKI_SYSTEM + "\n\n" + prompt}],
                    tools=[],
                    tool_choice="none",
                    timeout_s=90,
                )
                llm_data = self._parse_json(result.text)
                contradiction_hints = llm_data.get("contradiction_hints", [])
                for hint in contradiction_hints:
                    issues.append(
                        WikiLintIssue(severity="warning", kind="contradiction", detail=hint)
                    )

                for hint in llm_data.get("stale_hints", []):
                    issues.append(WikiLintIssue(severity="info", kind="stale", detail=hint))

                llm_missing: list[str] = llm_data.get("missing_concept_pages", [])
                missing_concept_pages.extend(llm_missing)
                for item in llm_missing:
                    issues.append(WikiLintIssue(severity="info", kind="missing_page", detail=item))

                suggestions = llm_data.get("suggestions", [])
            except Exception:
                pass

        healthy = not any(i.severity == "error" for i in issues)
        result = WikiLintResult(
            issues=issues,
            orphan_pages=orphan_pages,
            missing_concept_pages=missing_concept_pages[:20],
            contradiction_hints=contradiction_hints,
            suggestions=suggestions,
            stale_pages=stale_pages[:20],
            low_confidence_pages=low_confidence_pages[:20],
            superseded_pages=superseded_pages[:20],
            total_pages=total,
            healthy=healthy,
        )

        if write_log:
            self._idx.append_log(
                "lint",
                f"{total} pages checked",
                extra_lines=[
                    f"- Orphans: {len(orphan_pages)}",
                    f"- Missing pages: {len(missing_concept_pages)}",
                    f"- Low confidence: {len(low_confidence_pages)}",
                    f"- Stale: {len(stale_pages)}",
                    f"- Issues: {len(issues)}",
                ],
            )

        context = {
            "pages": pages,
            "page_by_slug": page_by_slug,
            "inbound": inbound,
            "missing_mentions": missing_mentions,
            "orphan_pages": orphan_pages,
            "stale_pages": stale_pages,
        }
        return result, context

    def _apply_safe_repairs(self, context: dict[str, Any]) -> list[str]:
        page_by_slug: dict[str, WikiPage] = dict(context.get("page_by_slug") or {})
        missing_mentions: dict[str, dict[str, Any]] = dict(context.get("missing_mentions") or {})
        orphan_pages: list[str] = list(context.get("orphan_pages") or [])
        stale_pages: list[str] = list(context.get("stale_pages") or [])

        llm_plan = self._plan_repairs_with_llm(context) if self._provider else []
        actions: list[str] = []
        applied_targets: set[tuple[str, str]] = set()

        for repair in llm_plan:
            action = str(repair.get("action") or "").strip()
            target_slug = str(repair.get("target_slug") or "").strip()
            if action and target_slug:
                applied_targets.add((action, target_slug))

        for missing_slug, data in missing_mentions.items():
            if ("create_stub", missing_slug) in applied_targets:
                continue
            if self._svc.exists(missing_slug):
                continue
            title = str(data.get("title") or missing_slug.replace("-", " ").title()).strip()
            mentions = list(data.get("mentions") or [])
            body = self._stub_page_body(title, mentions, page_by_slug)
            page = self._svc.create(
                title,
                WikiPageType.CONCEPT,
                body,
                tags=["stub", "auto-generated"],
                sources=mentions,
                confidence=0.35,
                tier="working",
                retention_days=30,
            )
            actions.append(f"created-stub:{page.slug}")
            page_by_slug[page.slug] = page

        for slug in stale_pages:
            if ("mark_stale", slug) in applied_targets:
                continue
            page = self._svc.read(slug)
            if page is None:
                continue
            updated_body = _ensure_stale_notice(page)
            if updated_body != page.body:
                self._svc.update_body(slug, updated_body)
                actions.append(f"marked-stale:{slug}")

        for slug in orphan_pages:
            if ("link_orphan", slug) in applied_targets:
                continue
            page = self._svc.read(slug)
            if page is None:
                continue
            candidate = _best_inbound_candidate(
                page, [self._svc.read(s) for s in page_by_slug if s != slug]
            )
            if candidate is None:
                continue
            updated_body = _ensure_related_link(candidate.body, page.title)
            if updated_body != candidate.body:
                self._svc.update_body(candidate.slug, updated_body)
                actions.append(f"linked-orphan:{candidate.slug}->{slug}")

        for repair in llm_plan:
            action = str(repair.get("action") or "").strip()
            target_slug = str(repair.get("target_slug") or "").strip()
            if action == "create_stub" and target_slug and not self._svc.exists(target_slug):
                data = missing_mentions.get(target_slug, {})
                title = str(repair.get("title") or data.get("title") or target_slug).strip()
                mentions = [str(x) for x in repair.get("from_pages") or data.get("mentions") or []]
                body = self._stub_page_body(title, mentions, page_by_slug)
                page = self._svc.create(
                    title,
                    WikiPageType.CONCEPT,
                    body,
                    tags=["stub", "auto-generated", "llm-repair"],
                    sources=mentions,
                    confidence=0.35,
                    tier="working",
                    retention_days=30,
                )
                actions.append(f"created-stub:{page.slug}")
                page_by_slug[page.slug] = page
            elif action == "mark_stale" and target_slug:
                page = self._svc.read(target_slug)
                if page is None:
                    continue
                updated_body = _ensure_stale_notice(page)
                if updated_body != page.body:
                    self._svc.update_body(target_slug, updated_body)
                    actions.append(f"marked-stale:{target_slug}")
            elif action == "link_orphan" and target_slug:
                target = self._svc.read(target_slug)
                source_slug = str(repair.get("source_slug") or "").strip()
                source = self._svc.read(source_slug) if source_slug else None
                if target is None:
                    continue
                if source is None:
                    source = _best_inbound_candidate(
                        target,
                        [self._svc.read(s) for s in page_by_slug if s != target_slug],
                    )
                if source is None:
                    continue
                updated_body = _ensure_related_link(source.body, target.title)
                if updated_body != source.body:
                    self._svc.update_body(source.slug, updated_body)
                    actions.append(f"linked-orphan:{source.slug}->{target_slug}")

        return actions

    def _plan_repairs_with_llm(self, context: dict[str, Any]) -> list[dict[str, Any]]:
        pages: list[WikiPage] = list(context.get("pages") or [])
        missing_mentions: dict[str, dict[str, Any]] = dict(context.get("missing_mentions") or {})
        orphan_pages: list[str] = list(context.get("orphan_pages") or [])
        stale_pages: list[str] = list(context.get("stale_pages") or [])

        issue_lines: list[str] = []
        for slug in orphan_pages[:5]:
            page = self._svc.read(slug)
            if page is not None:
                issue_lines.append(f"- orphan: {page.slug} | {page.title}")
        for slug, data in list(missing_mentions.items())[:5]:
            mentions = ", ".join(data.get("mentions") or [])
            issue_lines.append(f"- missing_page: {slug} | {data.get('title')} | from {mentions}")
        for slug in stale_pages[:5]:
            page = self._svc.read(slug)
            if page is not None:
                issue_lines.append(f"- stale: {page.slug} | {page.title}")
        if not issue_lines:
            return []

        page_context = "\n\n---\n\n".join(
            _repair_page_context(page) for page in pages[: min(len(pages), 10)]
        )
        prompt = PLAN_WIKI_REPAIRS.format(
            issues="\n".join(issue_lines),
            page_context=page_context,
        )
        try:
            result = self._provider.generate(
                messages=[{"role": "user", "content": WIKI_SYSTEM + "\n\n" + prompt}],
                tools=[],
                tool_choice="none",
                timeout_s=90,
            )
            data = self._parse_json(result.text)
            repairs = data.get("repairs") or []
            if isinstance(repairs, list):
                return [r for r in repairs if isinstance(r, dict)][:8]
        except Exception:
            return []
        return []

    def _stub_page_body(
        self,
        title: str,
        mentions: list[str],
        page_by_slug: dict[str, WikiPage],
    ) -> str:
        if self._provider:
            page_context = "\n\n---\n\n".join(
                _repair_page_context(page_by_slug[slug])
                for slug in mentions
                if slug in page_by_slug
            )
            mention_pages = (
                ", ".join(
                    f"[[{page_by_slug[slug].title}]]" for slug in mentions if slug in page_by_slug
                )
                or "none"
            )
            prompt = GENERATE_STUB_PAGE.format(
                title=title,
                mention_pages=mention_pages,
                page_context=page_context or "No additional context available.",
            )
            try:
                result = self._provider.generate(
                    messages=[{"role": "user", "content": WIKI_SYSTEM + "\n\n" + prompt}],
                    tools=[],
                    tool_choice="none",
                    timeout_s=60,
                )
                body = result.text.strip()
                if body:
                    return body
            except Exception:
                pass
        return _stub_page_body(title, mentions, page_by_slug)

    def _parse_json(self, text: str) -> dict[str, Any]:
        text = re.sub(r"^```[a-z]*\n?", "", text.strip(), flags=re.MULTILINE)
        text = re.sub(r"\n?```$", "", text.strip(), flags=re.MULTILINE)
        text = text.strip()
        start = text.find("{")
        end = text.rfind("}") + 1
        if start == -1 or end == 0:
            return {}
        return json.loads(text[start:end])


def _stub_page_body(title: str, mentions: list[str], page_by_slug: dict[str, WikiPage]) -> str:
    mention_links = (
        ", ".join(f"[[{page_by_slug[s].title}]]" for s in mentions if s in page_by_slug)
        or "none yet"
    )
    return (
        f"# {title}\n\n"
        "> Auto-generated stub from wiki lint repair. Expand with real evidence.\n\n"
        "## Summary\n"
        "This page was created to repair a broken wikilink and preserve graph integrity.\n\n"
        "## Related\n"
        f"{mention_links}\n\n"
        "## Sources\n"
        f"- Mentioned from: {mention_links}\n"
    )


def _repair_page_context(page: WikiPage) -> str:
    return (
        f"### {page.title} ({page.slug})\n"
        f"- type: {page.page_type.value}\n"
        f"- tags: {', '.join(page.tags) or 'none'}\n"
        f"- confidence: {page.effective_confidence():.2f}\n\n"
        f"{page.body[:_MAX_PAGE_CHARS]}"
    )


def _ensure_stale_notice(page: WikiPage) -> str:
    marker = "> Stale note:"
    if marker in page.body:
        return page.body
    note = (
        f"{marker} this page has not been refreshed within {page.retention_days} days. "
        "Reconfirm against newer sources before relying on it.\n\n"
    )
    return note + page.body


def _ensure_related_link(body: str, title: str) -> str:
    link = f"[[{title}]]"
    if link in body:
        return body
    if "## Related" in body:
        lines = body.splitlines()
        for idx, line in enumerate(lines):
            if line.strip() == "## Related":
                insert_at = idx + 1
                while insert_at < len(lines) and lines[insert_at].strip() == "":
                    insert_at += 1
                lines.insert(insert_at, f"- {link}")
                return "\n".join(lines)
    suffix = "" if body.endswith("\n") else "\n"
    return body + suffix + "\n## Related\n- " + link + "\n"


def _best_inbound_candidate(page: WikiPage, candidates: list[WikiPage | None]) -> WikiPage | None:
    best: tuple[float, WikiPage] | None = None
    for candidate in candidates:
        if candidate is None:
            continue
        if candidate.page_type in {WikiPageType.SOURCE, WikiPageType.ANSWER}:
            continue
        score = 0.0
        score += len(set(page.tags) & set(candidate.tags)) * 2.0
        score += len(set(page.sources) & set(candidate.sources)) * 1.5
        if candidate.page_type == page.page_type:
            score += 0.75
        if score <= 0:
            continue
        if best is None or score > best[0]:
            best = (score, candidate)
    return best[1] if best else None
