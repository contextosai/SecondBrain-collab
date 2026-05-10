"""WikiService — CRUD for wiki pages stored as markdown files with YAML frontmatter."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

import frontmatter

from .models import WikiPage, WikiPageType, WikiRelationship, clamp_score

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .memory_bridge import WikiMemoryBridge


def _slugify(text: str) -> str:
    """Convert arbitrary text to a URL-safe slug (max 80 chars)."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_-]+", "-", text)
    text = re.sub(r"^-+|-+$", "", text)
    return text[:80]


_SUBDIR: dict[WikiPageType, str] = {
    WikiPageType.ENTITY: "entities",
    WikiPageType.CONCEPT: "concepts",
    WikiPageType.SOURCE: "sources",
    WikiPageType.SYNTHESIS: "synthesis",
    WikiPageType.ANSWER: "answers",
}


class WikiService:
    """Read/write wiki pages to vault/wiki/ as markdown files with YAML frontmatter."""

    def __init__(
        self,
        wiki_dir: Path,
        *,
        memory_bridge: "WikiMemoryBridge | None" = None,
    ) -> None:
        self.wiki_dir = wiki_dir
        self.wiki_dir.mkdir(parents=True, exist_ok=True)
        for subdir in _SUBDIR.values():
            (self.wiki_dir / subdir).mkdir(exist_ok=True)
        # Optional bridge to long-term memory. When set, every successful
        # ``create`` / ``update_body`` mirrors the page as sub-page chunks
        # so ``WikiQuerier`` can fold chunk-level FTS hits back to slugs.
        # ``touch`` does not write through — access bookkeeping is wiki-
        # local and would just churn LTM rows for no retrieval benefit.
        self._memory_bridge = memory_bridge

    # ------------------------------------------------------------------
    # Path helpers
    # ------------------------------------------------------------------

    def slugify(self, title: str) -> str:
        return _slugify(title)

    def subdir(self, page_type: WikiPageType) -> Path:
        return self.wiki_dir / _SUBDIR[page_type]

    def page_path(self, slug: str, page_type: WikiPageType) -> Path:
        return self.subdir(page_type) / f"{slug}.md"

    def find_path(self, slug: str) -> Path | None:
        """Find the file path for a slug, searching all type subdirs."""
        for pt in WikiPageType:
            path = self.page_path(slug, pt)
            if path.exists():
                return path
        return None

    def find_type(self, slug: str) -> WikiPageType | None:
        for pt in WikiPageType:
            if self.page_path(slug, pt).exists():
                return pt
        return None

    # ------------------------------------------------------------------
    # Core CRUD
    # ------------------------------------------------------------------

    def exists(self, slug: str) -> bool:
        return self.find_path(slug) is not None

    def read(self, slug: str) -> WikiPage | None:
        path = self.find_path(slug)
        if path is None:
            return None
        return self._load(path)

    def _load(self, path: Path) -> WikiPage:
        post = frontmatter.load(str(path))
        raw_relationships = post.metadata.get("relationships") or []
        relationships = [WikiRelationship.model_validate(item) for item in raw_relationships]
        return WikiPage(
            slug=post.metadata["slug"],
            title=post.metadata["title"],
            page_type=WikiPageType(post.metadata["type"]),
            body=post.content,
            tags=post.metadata.get("tags") or [],
            sources=post.metadata.get("sources") or [],
            created_at=datetime.fromisoformat(str(post.metadata["created_at"])),
            updated_at=datetime.fromisoformat(str(post.metadata["updated_at"])),
            confidence=float(
                post.metadata.get(
                    "confidence",
                    _baseline_confidence(WikiPageType(post.metadata["type"])),
                )
            ),
            quality_score=float(
                post.metadata.get("quality_score", _estimate_quality(post.content))
            ),
            evidence_count=int(
                post.metadata.get("evidence_count", len(post.metadata.get("sources") or []))
            ),
            access_count=int(post.metadata.get("access_count", 0)),
            last_accessed_at=(
                datetime.fromisoformat(str(post.metadata["last_accessed_at"]))
                if post.metadata.get("last_accessed_at")
                else None
            ),
            retention_days=int(
                post.metadata.get(
                    "retention_days",
                    _default_retention_days(WikiPageType(post.metadata["type"])),
                )
            ),
            tier=str(post.metadata.get("tier", _default_tier(WikiPageType(post.metadata["type"])))),
            supersedes=list(post.metadata.get("supersedes") or []),
            superseded_by=list(post.metadata.get("superseded_by") or []),
            relationships=relationships,
        )

    def write(self, page: WikiPage) -> Path:
        path = self.page_path(page.slug, page.page_type)
        post = frontmatter.Post(
            page.body,
            slug=page.slug,
            title=page.title,
            type=page.page_type.value,
            tags=page.tags,
            sources=page.sources,
            created_at=page.created_at.isoformat(),
            updated_at=page.updated_at.isoformat(),
            confidence=clamp_score(page.confidence),
            quality_score=clamp_score(page.quality_score),
            evidence_count=max(int(page.evidence_count), len(page.sources)),
            access_count=max(int(page.access_count), 0),
            last_accessed_at=page.last_accessed_at.isoformat() if page.last_accessed_at else None,
            retention_days=max(int(page.retention_days), 1),
            tier=page.tier,
            supersedes=sorted(set(page.supersedes)),
            superseded_by=sorted(set(page.superseded_by)),
            relationships=[rel.model_dump(mode="json") for rel in page.relationships],
        )
        path.write_text(frontmatter.dumps(post), encoding="utf-8")
        return path

    def create(
        self,
        title: str,
        page_type: WikiPageType,
        body: str,
        tags: list[str] | None = None,
        sources: list[str] | None = None,
        *,
        confidence: float | None = None,
        quality_score: float | None = None,
        tier: str | None = None,
        retention_days: int | None = None,
        supersedes: list[str] | None = None,
        superseded_by: list[str] | None = None,
        relationships: list[WikiRelationship] | None = None,
    ) -> WikiPage:
        """Create a new page, deduplicating the slug if needed."""
        slug = self.slugify(title)
        base = slug
        i = 2
        while self.exists(slug):
            slug = f"{base}-{i}"
            i += 1
        now = datetime.now(tz=timezone.utc)
        page = WikiPage(
            slug=slug,
            title=title,
            page_type=page_type,
            body=body,
            tags=tags or [],
            sources=sources or [],
            created_at=now,
            updated_at=now,
            confidence=clamp_score(
                confidence
                if confidence is not None
                else _baseline_confidence(page_type, sources=sources or [])
            ),
            quality_score=clamp_score(
                quality_score if quality_score is not None else _estimate_quality(body)
            ),
            evidence_count=max(1 if sources else 0, len(sources or [])),
            retention_days=max(
                int(retention_days)
                if retention_days is not None
                else _default_retention_days(page_type),
                1,
            ),
            tier=tier or _default_tier(page_type),
            supersedes=list(supersedes or []),
            superseded_by=list(superseded_by or []),
            relationships=list(relationships or []),
        )
        self.write(page)
        self._mirror_to_memory(page)
        return page

    def update_body(
        self,
        slug: str,
        body: str,
        tags: list[str] | None = None,
        new_sources: list[str] | None = None,
        *,
        confidence: float | None = None,
        quality_score: float | None = None,
        tier: str | None = None,
        retention_days: int | None = None,
        supersedes: list[str] | None = None,
        superseded_by: list[str] | None = None,
        relationships: list[WikiRelationship] | None = None,
    ) -> WikiPage | None:
        """Update body (and optionally tags/sources) of an existing page."""
        page = self.read(slug)
        if page is None:
            return None
        page.body = body
        page.updated_at = datetime.now(tz=timezone.utc)
        if tags is not None:
            page.tags = tags
        if new_sources:
            page.sources = sorted(set(page.sources) | set(new_sources))
        if confidence is not None:
            page.confidence = clamp_score(confidence)
        elif new_sources:
            page.confidence = clamp_score(
                max(page.confidence, _baseline_confidence(page.page_type, sources=page.sources))
            )
        page.quality_score = clamp_score(
            quality_score if quality_score is not None else _estimate_quality(body)
        )
        page.evidence_count = max(page.evidence_count, len(page.sources), 1 if new_sources else 0)
        if tier is not None:
            page.tier = tier
        if retention_days is not None:
            page.retention_days = max(int(retention_days), 1)
        if supersedes is not None:
            page.supersedes = sorted(set(supersedes))
        if superseded_by is not None:
            page.superseded_by = sorted(set(superseded_by))
        if relationships is not None:
            page.relationships = list(relationships)
        self.write(page)
        self._mirror_to_memory(page)
        return page

    def touch(self, slug: str) -> WikiPage | None:
        """Record access to a page so retention can decay more slowly."""
        page = self.read(slug)
        if page is None:
            return None
        page.access_count += 1
        page.last_accessed_at = datetime.now(tz=timezone.utc)
        self.write(page)
        return page

    def mark_superseded(self, old_slug: str, new_slug: str) -> None:
        """Link two pages through explicit supersession metadata."""
        old_page = self.read(old_slug)
        new_page = self.read(new_slug)
        if old_page is None or new_page is None:
            return
        old_page.superseded_by = sorted(set(old_page.superseded_by) | {new_slug})
        new_page.supersedes = sorted(set(new_page.supersedes) | {old_slug})
        old_page.confidence = clamp_score(old_page.confidence * 0.7)
        self.write(old_page)
        self.write(new_page)

    # ------------------------------------------------------------------
    # Iteration
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Memory-bridge plumbing
    # ------------------------------------------------------------------

    def _mirror_to_memory(self, page: WikiPage) -> None:
        if self._memory_bridge is None:
            return
        try:
            self._memory_bridge.write_page(page)
        except Exception:
            # Wiki writes must not be blocked by memory-layer failures.
            return

    def attach_memory_bridge(self, bridge: "WikiMemoryBridge | None") -> None:
        """Late-binding hook for callers that build the bridge after the service."""
        self._memory_bridge = bridge

    @property
    def memory_bridge(self) -> "WikiMemoryBridge | None":
        return self._memory_bridge

    def all_pages(self) -> Iterator[WikiPage]:
        """Iterate over every page in the wiki."""
        for pt in WikiPageType:
            subdir = self.subdir(pt)
            if subdir.exists():
                for path in sorted(subdir.glob("*.md")):
                    try:
                        yield self._load(path)
                    except Exception:
                        continue

    def pages_by_type(self, page_type: WikiPageType) -> list[WikiPage]:
        return [p for p in self.all_pages() if p.page_type == page_type]

    def count(self) -> int:
        return sum(1 for _ in self.all_pages())

    def all_slugs(self) -> list[str]:
        return [p.slug for p in self.all_pages()]

    def find_by_title(self, title: str) -> WikiPage | None:
        slug = self.slugify(title)
        return self.read(slug)


def _estimate_quality(body: str) -> float:
    headings = len(re.findall(r"^##?\s+", body, flags=re.MULTILINE))
    wikilinks = len(re.findall(r"\[\[([^\]]+)\]\]", body))
    bullets = len(re.findall(r"^\s*-\s+", body, flags=re.MULTILINE))
    has_sources = "## Sources" in body
    has_related = "## Related" in body
    score = 0.25
    if len(body.strip()) >= 200:
        score += 0.15
    if len(body.strip()) >= 600:
        score += 0.1
    if headings >= 3:
        score += 0.15
    if bullets >= 3:
        score += 0.1
    if has_related or wikilinks:
        score += 0.15
    if has_sources:
        score += 0.1
    return clamp_score(score)


def _baseline_confidence(
    page_type: WikiPageType | None = None,
    *,
    sources: list[str] | None = None,
) -> float:
    page_type = page_type or WikiPageType.CONCEPT
    base = {
        WikiPageType.ENTITY: 0.55,
        WikiPageType.CONCEPT: 0.58,
        WikiPageType.SOURCE: 0.7,
        WikiPageType.SYNTHESIS: 0.62,
        WikiPageType.ANSWER: 0.5,
    }.get(page_type, 0.55)
    source_bonus = min(len(sources or []), 4) * 0.06
    return clamp_score(base + source_bonus)


def _default_retention_days(page_type: WikiPageType) -> int:
    return {
        WikiPageType.ENTITY: 180,
        WikiPageType.CONCEPT: 180,
        WikiPageType.SOURCE: 45,
        WikiPageType.SYNTHESIS: 120,
        WikiPageType.ANSWER: 60,
    }[page_type]


def _default_tier(page_type: WikiPageType) -> str:
    return {
        WikiPageType.ENTITY: "semantic",
        WikiPageType.CONCEPT: "semantic",
        WikiPageType.SOURCE: "episodic",
        WikiPageType.SYNTHESIS: "semantic",
        WikiPageType.ANSWER: "working",
    }[page_type]
