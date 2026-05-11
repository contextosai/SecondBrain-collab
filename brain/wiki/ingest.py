"""WikiIngestor — reads a source and integrates it into the wiki via LLM."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from brain.providers.base import LLMProvider

from .index import WikiIndex
from .models import WikiIngestResult, WikiPageType, WikiRelationship
from .prompts import (
    ANALYZE_SOURCE,
    GENERATE_CONCEPT_PAGE,
    GENERATE_ENTITY_PAGE,
    GENERATE_SOURCE_PAGE,
    UPDATE_CONCEPT_PAGE,
    UPDATE_ENTITY_PAGE,
    WIKI_SYSTEM,
)
from .service import WikiService

# Maximum source chars sent to the LLM (keeps prompts under ~32k tokens)
_MAX_SOURCE_CHARS = 40_000
# Maximum entities/concepts to create/update per ingest
_MAX_ENTITIES = 6
_MAX_CONCEPTS = 4


class WikiIngestor:
    """Reads a source, calls the LLM to analyse it, and writes/updates wiki pages."""

    def __init__(
        self,
        service: WikiService,
        index: WikiIndex,
        provider: LLMProvider,
    ) -> None:
        self._svc = service
        self._idx = index
        self._provider = provider
        self._llm_calls = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def ingest(self, source: str, title: str | None = None) -> WikiIngestResult:
        """Main entry point.

        source: file path or HTTP(S) URL
        title:  optional override for the source title
        """
        t0 = time.time()
        self._llm_calls = 0

        # 1. Read source text
        content, resolved_title, source_path = self._read_source(source, title)

        # 2. LLM analysis
        analysis = self._analyze(content, resolved_title, source_path)
        inferred_title = analysis.get("inferred_title") or resolved_title
        summary = analysis.get("summary", "")
        entities = analysis.get("entities", [])[:_MAX_ENTITIES]
        concepts = analysis.get("concepts", [])[:_MAX_CONCEPTS]
        relationships = self._normalise_relationships(
            analysis.get("relationships", []), source_path
        )
        key_facts: list[str] = analysis.get("key_facts", [])
        tags: list[str] = analysis.get("tags", [])

        pages_created: list[str] = []
        pages_updated: list[str] = []

        # 3. Create/update entity pages
        for ent in entities:
            name = ent.get("name", "").strip()
            if not name:
                continue
            ent_facts = [f for f in key_facts if name.lower() in f.lower()][:5]
            slug = self._svc.slugify(name)
            rels = self._relationships_for_title(name, relationships)
            if self._svc.exists(slug):
                page = self._svc.read(slug)
                assert page is not None
                new_body = self._update_entity(name, inferred_title, page.body, ent_facts)
                self._svc.update_body(
                    slug,
                    new_body,
                    new_sources=[source_path],
                    relationships=_merge_relationships(page.relationships, rels),
                )
                pages_updated.append(slug)
            else:
                body = self._generate_entity(
                    name,
                    ent.get("type", "other"),
                    ent.get("description", ""),
                    tags,
                    inferred_title,
                    ent_facts,
                )
                page = self._svc.create(
                    name,
                    WikiPageType.ENTITY,
                    body,
                    tags=tags,
                    sources=[source_path],
                    relationships=rels,
                )
                pages_created.append(page.slug)

        # 4. Create/update concept pages
        for con in concepts:
            name = con.get("name", "").strip()
            if not name:
                continue
            con_facts = [f for f in key_facts if name.lower() in f.lower()][:5]
            slug = self._svc.slugify(name)
            rels = self._relationships_for_title(name, relationships)
            if self._svc.exists(slug):
                page = self._svc.read(slug)
                assert page is not None
                new_body = self._update_concept(name, inferred_title, page.body, con_facts)
                self._svc.update_body(
                    slug,
                    new_body,
                    new_sources=[source_path],
                    relationships=_merge_relationships(page.relationships, rels),
                )
                pages_updated.append(slug)
            else:
                body = self._generate_concept(
                    name, con.get("description", ""), tags, inferred_title, con_facts
                )
                page = self._svc.create(
                    name,
                    WikiPageType.CONCEPT,
                    body,
                    tags=tags,
                    sources=[source_path],
                    relationships=rels,
                )
                pages_created.append(page.slug)

        # 5. Write source summary page
        source_slug = self._generate_source_page(
            inferred_title,
            source_path,
            summary,
            key_facts,
            [e.get("name", "") for e in entities],
            [c.get("name", "") for c in concepts],
            relationships,
        )
        pages_created.append(source_slug)

        # 6. Rebuild index + append log
        all_pages = list(self._svc.all_pages())
        self._idx.rebuild(all_pages)
        extra = [
            f"- Created: {', '.join(pages_created) or 'none'}",
            f"- Updated: {', '.join(pages_updated) or 'none'}",
            f"- Entities: {', '.join(e.get('name', '') for e in entities)}",
            f"- Concepts: {', '.join(c.get('name', '') for c in concepts)}",
            f"- Relationships: {', '.join(_describe_relationship(rel) for rel in relationships[:10]) or 'none'}",  # noqa: E501
        ]
        self._idx.append_log("ingest", inferred_title, extra_lines=extra)

        return WikiIngestResult(
            source_path=source_path,
            source_title=inferred_title,
            pages_created=pages_created,
            pages_updated=pages_updated,
            source_page_slug=source_slug,
            entities_found=[e.get("name", "") for e in entities],
            concepts_found=[c.get("name", "") for c in concepts],
            relationships_found=[_describe_relationship(rel) for rel in relationships],
            llm_calls=self._llm_calls,
            duration_s=round(time.time() - t0, 2),
        )

    # ------------------------------------------------------------------
    # Source reading
    # ------------------------------------------------------------------

    def _read_source(self, source: str, title: str | None) -> tuple[str, str, str]:
        """Return (content, title, source_path)."""
        parsed = urlparse(source)
        if parsed.scheme in ("http", "https"):
            return self._fetch_url(source, title)
        return self._read_file(Path(source), title)

    def _read_file(self, path: Path, title: str | None) -> tuple[str, str, str]:
        if not path.exists():
            raise FileNotFoundError(f"Source not found: {path}")
        suffix = path.suffix.lower()
        if suffix in (".md", ".txt", ".markdown"):
            content = path.read_text(encoding="utf-8", errors="replace")
        elif suffix == ".pdf":
            content = self._read_pdf(path)
        else:
            content = path.read_text(encoding="utf-8", errors="replace")
        resolved_title = title or path.stem.replace("-", " ").replace("_", " ").title()
        return content[:_MAX_SOURCE_CHARS], resolved_title, str(path)

    def _read_pdf(self, path: Path) -> str:
        try:
            import pypdf  # type: ignore

            reader = pypdf.PdfReader(str(path))
            pages = [p.extract_text() or "" for p in reader.pages]
            return "\n".join(pages)
        except ImportError:
            pass
        try:
            import pdfplumber  # type: ignore

            with pdfplumber.open(str(path)) as pdf:
                return "\n".join(p.extract_text() or "" for p in pdf.pages)
        except ImportError:
            raise RuntimeError("Install pypdf or pdfplumber to ingest PDF files.")

    def _fetch_url(self, url: str, title: str | None) -> tuple[str, str, str]:
        try:
            import httpx  # type: ignore

            resp = httpx.get(url, follow_redirects=True, timeout=30)
            resp.raise_for_status()
            content = resp.text
        except ImportError:
            from urllib.request import urlopen

            with urlopen(url, timeout=30) as r:
                content = r.read().decode("utf-8", errors="replace")

        # Strip HTML tags if needed
        if "<html" in content[:500].lower():
            content = _strip_html(content)

        resolved_title = title or _title_from_url(url)
        return content[:_MAX_SOURCE_CHARS], resolved_title, url

    # ------------------------------------------------------------------
    # LLM helpers
    # ------------------------------------------------------------------

    def _call(self, user_prompt: str) -> str:
        self._llm_calls += 1
        result = self._provider.generate(
            messages=[
                {"role": "user", "content": user_prompt},
            ],
            tools=[],
            tool_choice="none",
            timeout_s=120,
        )
        return result.text.strip()

    def _call_with_system(self, user_prompt: str) -> str:
        self._llm_calls += 1
        result = self._provider.generate(
            messages=[
                {"role": "user", "content": WIKI_SYSTEM + "\n\n" + user_prompt},
            ],
            tools=[],
            tool_choice="none",
            timeout_s=120,
        )
        return result.text.strip()

    def _parse_json(self, text: str) -> dict[str, Any]:
        """Extract and parse the first JSON object from LLM output."""
        # Strip markdown fences
        text = re.sub(r"^```[a-z]*\n?", "", text.strip(), flags=re.MULTILINE)
        text = re.sub(r"\n?```$", "", text.strip(), flags=re.MULTILINE)
        text = text.strip()
        # Find the first { ... }
        start = text.find("{")
        end = text.rfind("}") + 1
        if start == -1 or end == 0:
            raise ValueError("No JSON object found in LLM response")
        return json.loads(text[start:end])

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------

    def _analyze(self, content: str, title: str, source_path: str) -> dict[str, Any]:
        prompt = ANALYZE_SOURCE.format(
            title=title,
            source_path=source_path,
            content=content,
        )
        try:
            raw = self._call_with_system(prompt)
        except Exception:
            return _fallback_analysis(content, title)
        try:
            return self._parse_json(raw)
        except Exception:
            return {
                "inferred_title": title,
                "summary": _safe_excerpt(raw, limit=500),
                "entities": [],
                "concepts": [],
                "relationships": [],
                "key_facts": [],
                "tags": [],
            }

    # ------------------------------------------------------------------
    # Page generation / update
    # ------------------------------------------------------------------

    def _generate_entity(
        self,
        name: str,
        entity_type: str,
        description: str,
        tags: list[str],
        source_title: str,
        key_facts: list[str],
    ) -> str:
        prompt = GENERATE_ENTITY_PAGE.format(
            name=name,
            entity_type=entity_type,
            description=description,
            tags=", ".join(tags),
            source_title=source_title,
            key_facts="\n".join(f"- {f}" for f in key_facts)
            if key_facts
            else "- (see source summary)",
        )
        try:
            return self._call_with_system(prompt)
        except Exception:
            return _fallback_entity_page(
                name=name,
                entity_type=entity_type,
                description=description,
                source_title=source_title,
                key_facts=key_facts,
                tags=tags,
            )

    def _update_entity(
        self, name: str, source_title: str, existing_body: str, new_facts: list[str]
    ) -> str:
        prompt = UPDATE_ENTITY_PAGE.format(
            name=name,
            source_title=source_title,
            existing_body=existing_body[:6000],
            new_facts="\n".join(f"- {f}" for f in new_facts)
            if new_facts
            else "- (see source summary)",
        )
        try:
            return self._call_with_system(prompt)
        except Exception:
            return _fallback_updated_page(
                title=name,
                existing_body=existing_body,
                source_title=source_title,
                new_facts=new_facts,
            )

    def _generate_concept(
        self,
        name: str,
        description: str,
        tags: list[str],
        source_title: str,
        key_facts: list[str],
    ) -> str:
        prompt = GENERATE_CONCEPT_PAGE.format(
            name=name,
            description=description,
            tags=", ".join(tags),
            source_title=source_title,
            key_facts="\n".join(f"- {f}" for f in key_facts)
            if key_facts
            else "- (see source summary)",
        )
        try:
            return self._call_with_system(prompt)
        except Exception:
            return _fallback_concept_page(
                name=name,
                description=description,
                source_title=source_title,
                key_facts=key_facts,
                tags=tags,
            )

    def _update_concept(
        self, name: str, source_title: str, existing_body: str, new_facts: list[str]
    ) -> str:
        prompt = UPDATE_CONCEPT_PAGE.format(
            name=name,
            source_title=source_title,
            existing_body=existing_body[:6000],
            new_facts="\n".join(f"- {f}" for f in new_facts)
            if new_facts
            else "- (see source summary)",
        )
        try:
            return self._call_with_system(prompt)
        except Exception:
            return _fallback_updated_page(
                title=name,
                existing_body=existing_body,
                source_title=source_title,
                new_facts=new_facts,
            )

    def _generate_source_page(
        self,
        title: str,
        source_path: str,
        summary: str,
        key_facts: list[str],
        entities: list[str],
        concepts: list[str],
        relationships: list[WikiRelationship],
    ) -> str:
        date = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
        prompt = GENERATE_SOURCE_PAGE.format(
            title=title,
            source_path=source_path,
            date=date,
            summary=summary,
            key_facts="\n".join(f"- {f}" for f in key_facts[:10]),
            entities=", ".join(f"[[{e}]]" for e in entities if e),
            concepts=", ".join(f"[[{c}]]" for c in concepts if c),
        )
        try:
            body = self._call_with_system(prompt)
        except Exception:
            body = _fallback_source_page(
                title=title,
                source_path=source_path,
                summary=summary,
                key_facts=key_facts,
                entities=entities,
                concepts=concepts,
                date=date,
            )
        slug = self._svc.slugify(f"source {title}")
        source_relationships = [
            WikiRelationship(
                target_slug=self._svc.slugify(name),
                target_title=name,
                relation="mentions",
                confidence=0.85,
                evidence_count=1,
                last_confirmed_at=datetime.now(tz=timezone.utc),
                source_refs=[source_path],
            )
            for name in dict.fromkeys([*entities, *concepts])
            if name
        ]
        source_relationships.extend(
            WikiRelationship(
                target_slug=rel.target_slug,
                target_title=rel.target_title,
                relation=f"observes_{rel.relation}",
                confidence=rel.confidence,
                evidence_count=rel.evidence_count,
                last_confirmed_at=rel.last_confirmed_at,
                source_refs=rel.source_refs,
            )
            for rel in relationships[:12]
        )
        # If a source page already exists, update it
        if self._svc.exists(slug):
            page = self._svc.read(slug)
            assert page is not None
            self._svc.update_body(
                slug,
                body,
                new_sources=[source_path],
                relationships=_merge_relationships(page.relationships, source_relationships),
            )
        else:
            page = self._svc.create(
                f"Source: {title}",
                WikiPageType.SOURCE,
                body,
                tags=["source"],
                sources=[source_path],
                relationships=source_relationships,
            )
            slug = page.slug
        return slug

    def _normalise_relationships(
        self,
        raw_relationships: list[dict[str, Any]],
        source_path: str,
    ) -> list[WikiRelationship]:
        now = datetime.now(tz=timezone.utc)
        results: list[WikiRelationship] = []
        seen: set[tuple[str, str]] = set()
        for item in raw_relationships:
            source_title = str(
                item.get("source") or item.get("from") or item.get("subject") or ""
            ).strip()
            target_title = str(
                item.get("target") or item.get("to") or item.get("object") or ""
            ).strip()
            relation = str(item.get("relation") or "related_to").strip().lower().replace(" ", "_")
            if not source_title or not target_title:
                continue
            key = (source_title.lower(), f"{relation}:{target_title.lower()}")
            if key in seen:
                continue
            seen.add(key)
            results.append(
                WikiRelationship(
                    source_slug=self._svc.slugify(source_title),
                    source_title=source_title,
                    target_slug=self._svc.slugify(target_title),
                    target_title=target_title,
                    relation=relation or "related_to",
                    confidence=_safe_confidence(item.get("confidence")),
                    evidence_count=1,
                    last_confirmed_at=now,
                    source_refs=[source_path],
                )
            )
        return results

    def _relationships_for_title(
        self,
        title: str,
        relationships: list[WikiRelationship],
    ) -> list[WikiRelationship]:
        title_norm = title.strip().lower()
        results: list[WikiRelationship] = []
        for rel in relationships:
            if rel.source_title is None:
                continue
            if str(rel.source_title).strip().lower() == title_norm:
                results.append(rel.model_copy(update={"source_refs": list(rel.source_refs)}))
        return results


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _strip_html(html: str) -> str:
    """Very lightweight HTML tag stripper."""
    # Remove scripts/styles
    html = re.sub(
        r"<(script|style)[^>]*>.*?</(script|style)>", "", html, flags=re.DOTALL | re.IGNORECASE
    )
    # Remove tags
    text = re.sub(r"<[^>]+>", " ", html)
    # Collapse whitespace
    text = re.sub(r"\s{2,}", "\n", text)
    return text.strip()


def _title_from_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    last_segment = path.split("/")[-1] if path else parsed.netloc
    title = re.sub(r"[-_]", " ", last_segment).title()
    return title or parsed.netloc


def _safe_excerpt(text: str, *, limit: int = 600) -> str:
    collapsed = " ".join(line.strip() for line in text.splitlines() if line.strip())
    if not collapsed:
        return "No summary available."
    return collapsed[:limit]


def _fallback_analysis(content: str, title: str) -> dict[str, Any]:
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    facts = [line for line in lines[:5] if len(line) > 8]
    return {
        "inferred_title": title,
        "summary": _safe_excerpt(content, limit=500),
        "entities": [],
        "concepts": [],
        "relationships": [],
        "key_facts": facts,
        "tags": [],
    }


def _merge_relationships(
    existing: list[WikiRelationship],
    fresh: list[WikiRelationship],
) -> list[WikiRelationship]:
    merged: dict[tuple[str, str], WikiRelationship] = {}
    for rel in [*existing, *fresh]:
        key = (rel.target_slug, rel.relation)
        if key not in merged:
            merged[key] = rel.model_copy(
                update={
                    "source_refs": list(rel.source_refs),
                    "evidence_count": max(rel.evidence_count, 1),
                }
            )
            continue
        prior = merged[key]
        merged[key] = prior.model_copy(
            update={
                "confidence": max(prior.confidence, rel.confidence),
                "evidence_count": max(prior.evidence_count, rel.evidence_count)
                + (1 if rel.source_refs else 0),
                "last_confirmed_at": rel.last_confirmed_at or prior.last_confirmed_at,
                "source_refs": sorted(set(prior.source_refs) | set(rel.source_refs)),
            }
        )
    return list(merged.values())


def _safe_confidence(value: Any) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except Exception:
        return 0.6


def _describe_relationship(rel: WikiRelationship) -> str:
    src = rel.source_title or rel.source_slug or "?"
    return f"{src} -[{rel.relation}]-> {rel.target_title}"


def _render_fact_lines(key_facts: list[str]) -> str:
    if not key_facts:
        return "- No structured facts extracted."
    return "\n".join(f"- {fact}" for fact in key_facts[:8])


def _render_tag_line(tags: list[str]) -> str:
    return ", ".join(tag for tag in tags if tag) or "none"


def _fallback_entity_page(
    *,
    name: str,
    entity_type: str,
    description: str,
    source_title: str,
    key_facts: list[str],
    tags: list[str],
) -> str:
    return (
        f"# {name}\n\n"
        f"## Type\n{entity_type or 'entity'}\n\n"
        f"## Summary\n{description or 'Captured from ingest fallback.'}\n\n"
        f"## Key Facts\n{_render_fact_lines(key_facts)}\n\n"
        f"## Source\n- {source_title}\n\n"
        f"## Tags\n{_render_tag_line(tags)}\n"
    )


def _fallback_concept_page(
    *,
    name: str,
    description: str,
    source_title: str,
    key_facts: list[str],
    tags: list[str],
) -> str:
    return (
        f"# {name}\n\n"
        f"## Summary\n{description or 'Captured from ingest fallback.'}\n\n"
        f"## Key Facts\n{_render_fact_lines(key_facts)}\n\n"
        f"## Source\n- {source_title}\n\n"
        f"## Tags\n{_render_tag_line(tags)}\n"
    )


def _fallback_updated_page(
    *,
    title: str,
    existing_body: str,
    source_title: str,
    new_facts: list[str],
) -> str:
    existing = existing_body.rstrip()
    if existing:
        existing += "\n\n"
    return f"{existing}## Update from {source_title}\n{_render_fact_lines(new_facts)}\n"


def _fallback_source_page(
    *,
    title: str,
    source_path: str,
    summary: str,
    key_facts: list[str],
    entities: list[str],
    concepts: list[str],
    date: str,
) -> str:
    entity_refs = ", ".join(f"[[{entity}]]" for entity in entities if entity) or "none"
    concept_refs = ", ".join(f"[[{concept}]]" for concept in concepts if concept) or "none"
    return (
        f"# Source: {title}\n\n"
        f"## Summary\n{summary or 'Captured with deterministic fallback.'}\n\n"
        f"## Key Facts\n{_render_fact_lines(key_facts)}\n\n"
        f"## Linked Entities\n{entity_refs}\n\n"
        f"## Linked Concepts\n{concept_refs}\n\n"
        f"## Provenance\n"
        f"- Source: {source_path}\n"
        f"- Ingested: {date}\n"
    )
