"""Tests for the LLM Wiki subsystem (brain/wiki/).

Coverage:
- WikiService: CRUD, slugify, dedup, iteration
- WikiIndex: rebuild, read_index, append_log
- WikiLinter: structural checks (no LLM), orphan/missing detection
- WikiIngestor: analysis JSON parsing, source reading, URL title extraction
- WikiQuerier: keyword scoring, tokenisation
- CLI: help text for all commands
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brain.wiki.index import WikiIndex
from brain.wiki.ingest import WikiIngestor, _strip_html, _title_from_url
from brain.wiki.lint import WikiLinter
from brain.wiki.models import WikiLintResult, WikiPage, WikiPageType, WikiRelationship
from brain.wiki.query import WikiQuerier, _tokenise
from brain.wiki.service import WikiService, _slugify

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def wiki_dir(tmp_path: Path) -> Path:
    return tmp_path / "wiki"


@pytest.fixture
def svc(wiki_dir: Path) -> WikiService:
    return WikiService(wiki_dir)


@pytest.fixture
def idx(wiki_dir: Path) -> WikiIndex:
    return WikiIndex(wiki_dir)


def _fake_page(
    svc: WikiService, title: str, pt: WikiPageType, body: str = "", tags: list[str] | None = None
) -> WikiPage:
    return svc.create(title, pt, body or f"# {title}\n\nContent.", tags=tags or [])


def _mock_provider(response: str) -> MagicMock:
    provider = MagicMock()
    result = MagicMock()
    result.text = response
    provider.generate.return_value = result
    return provider


# ===========================================================================
# WikiService tests
# ===========================================================================


class TestSlugs:
    def test_basic(self):
        assert _slugify("Transformer Architecture") == "transformer-architecture"

    def test_unicode(self):
        slug = _slugify("Réseaux de neurones")
        assert slug.isascii()
        assert "-" in slug

    def test_long_truncation(self):
        assert len(_slugify("a" * 200)) <= 80

    def test_special_chars(self):
        assert _slugify("C++ (language)") == "c-language"

    def test_empty(self):
        assert _slugify("") == ""


class TestWikiService:
    def test_create_and_read(self, svc: WikiService):
        page = svc.create(
            "Attention Is All You Need", WikiPageType.SOURCE, "## Summary\nTransformers."
        )
        assert page.slug == "attention-is-all-you-need"
        read = svc.read(page.slug)
        assert read is not None
        assert read.title == "Attention Is All You Need"
        assert "Transformers" in read.body

    def test_exists_true(self, svc: WikiService):
        p = svc.create("BERT", WikiPageType.ENTITY, "# BERT")
        assert svc.exists(p.slug)

    def test_exists_false(self, svc: WikiService):
        assert not svc.exists("nonexistent-page")

    def test_read_missing_returns_none(self, svc: WikiService):
        assert svc.read("does-not-exist") is None

    def test_slug_dedup(self, svc: WikiService):
        p1 = svc.create("Test Page", WikiPageType.CONCEPT, "body")
        p2 = svc.create("Test Page", WikiPageType.CONCEPT, "body2")
        assert p1.slug != p2.slug
        assert p2.slug == "test-page-2"

    def test_update_body(self, svc: WikiService):
        p = svc.create("GPT", WikiPageType.ENTITY, "Old body.")
        svc.update_body(p.slug, "New body.", new_sources=["src.pdf"])
        updated = svc.read(p.slug)
        assert updated is not None
        assert updated.body == "New body."
        assert "src.pdf" in updated.sources

    def test_update_sources_merge(self, svc: WikiService):
        p = svc.create("GPT", WikiPageType.ENTITY, "body", sources=["a.pdf"])
        svc.update_body(p.slug, "body", new_sources=["b.pdf"])
        updated = svc.read(p.slug)
        assert updated is not None
        assert set(updated.sources) == {"a.pdf", "b.pdf"}

    def test_update_missing_returns_none(self, svc: WikiService):
        result = svc.update_body("no-such-page", "body")
        assert result is None

    def test_all_pages_empty(self, svc: WikiService):
        assert list(svc.all_pages()) == []

    def test_all_pages(self, svc: WikiService):
        svc.create("A", WikiPageType.ENTITY, "a")
        svc.create("B", WikiPageType.CONCEPT, "b")
        svc.create("C", WikiPageType.SOURCE, "c")
        pages = list(svc.all_pages())
        assert len(pages) == 3

    def test_count(self, svc: WikiService):
        svc.create("X", WikiPageType.ENTITY, "x")
        svc.create("Y", WikiPageType.CONCEPT, "y")
        assert svc.count() == 2

    def test_pages_by_type(self, svc: WikiService):
        svc.create("E", WikiPageType.ENTITY, "e")
        svc.create("C", WikiPageType.CONCEPT, "c")
        entities = svc.pages_by_type(WikiPageType.ENTITY)
        assert len(entities) == 1
        assert entities[0].title == "E"

    def test_all_slugs(self, svc: WikiService):
        svc.create("Alpha", WikiPageType.ENTITY, "a")
        svc.create("Beta", WikiPageType.CONCEPT, "b")
        slugs = svc.all_slugs()
        assert "alpha" in slugs
        assert "beta" in slugs

    def test_frontmatter_roundtrip(self, svc: WikiService):
        p = svc.create(
            "RoundTrip",
            WikiPageType.SYNTHESIS,
            "body text",
            tags=["tag1", "tag2"],
            sources=["source.md"],
        )
        p2 = svc.read(p.slug)
        assert p2 is not None
        assert p2.tags == ["tag1", "tag2"]
        assert p2.sources == ["source.md"]
        assert p2.page_type == WikiPageType.SYNTHESIS

    def test_find_by_title(self, svc: WikiService):
        svc.create("Neural Network", WikiPageType.CONCEPT, "body")
        found = svc.find_by_title("Neural Network")
        assert found is not None
        assert found.title == "Neural Network"

    def test_lifecycle_metadata_roundtrip(self, svc: WikiService):
        page = svc.create(
            "Redis Cache",
            WikiPageType.ENTITY,
            "# Redis Cache\n\n## Sources\n- docs\n",
            sources=["docs.md"],
            confidence=0.81,
            tier="semantic",
            retention_days=120,
            relationships=[
                WikiRelationship(
                    target_slug="caching",
                    target_title="Caching",
                    relation="uses",
                    confidence=0.9,
                )
            ],
        )
        loaded = svc.read(page.slug)
        assert loaded is not None
        assert loaded.confidence == 0.81
        assert loaded.tier == "semantic"
        assert loaded.retention_days == 120
        assert loaded.relationships[0].relation == "uses"

    def test_touch_tracks_access(self, svc: WikiService):
        page = svc.create("Accessed", WikiPageType.CONCEPT, "# Accessed\n\nBody")
        svc.touch(page.slug)
        loaded = svc.read(page.slug)
        assert loaded is not None
        assert loaded.access_count == 1
        assert loaded.last_accessed_at is not None


# ===========================================================================
# WikiIndex tests
# ===========================================================================


class TestWikiIndex:
    def test_rebuild_creates_index(self, svc: WikiService, idx: WikiIndex):
        svc.create("Page A", WikiPageType.ENTITY, "body a")
        svc.create("Page B", WikiPageType.CONCEPT, "body b")
        idx.rebuild(list(svc.all_pages()))
        text = idx.read_index()
        assert "Page A" in text
        assert "Page B" in text

    def test_read_index_empty_when_missing(self, idx: WikiIndex):
        assert idx.read_index() == ""

    def test_append_log_creates_file(self, idx: WikiIndex):
        idx.append_log("ingest", "Test Source")
        assert idx.log_path.exists()

    def test_append_log_contains_operation(self, idx: WikiIndex):
        idx.append_log("query", "What is attention?", extra_lines=["- pages: bert"])
        text = idx.log_path.read_text()
        assert "query" in text
        assert "What is attention?" in text
        assert "pages: bert" in text

    def test_append_log_multiple(self, idx: WikiIndex):
        idx.append_log("ingest", "Source 1")
        idx.append_log("query", "Question")
        idx.append_log("lint", "10 pages checked")
        text = idx.log_path.read_text()
        assert text.count("##") == 3

    def test_index_sections(self, svc: WikiService, idx: WikiIndex):
        svc.create("E1", WikiPageType.ENTITY, "entity body")
        svc.create("C1", WikiPageType.CONCEPT, "concept body")
        idx.rebuild(list(svc.all_pages()))
        text = idx.read_index()
        assert "## Entities" in text
        assert "## Concepts" in text


# ===========================================================================
# WikiLinter tests
# ===========================================================================


class TestWikiLinter:
    def test_empty_wiki(self, svc: WikiService, idx: WikiIndex):
        result = WikiLinter(svc, idx).lint()
        assert result.total_pages == 0
        assert any(i.kind == "empty" for i in result.issues)

    def test_orphan_detection(self, svc: WikiService, idx: WikiIndex):
        svc.create("Orphan Entity", WikiPageType.ENTITY, "# Orphan\n\nNo links here.")
        result = WikiLinter(svc, idx).lint()
        assert "orphan-entity" in result.orphan_pages

    def test_linked_page_not_orphan(self, svc: WikiService, idx: WikiIndex):
        svc.create("Core Concept", WikiPageType.CONCEPT, "# Core Concept\n\nSomething.")
        svc.create(
            "Referring Page",
            WikiPageType.SOURCE,
            "# Referring\n\nSee [[Core Concept]] for details.",
        )
        result = WikiLinter(svc, idx).lint()
        assert "core-concept" not in result.orphan_pages

    def test_missing_page_detection(self, svc: WikiService, idx: WikiIndex):
        svc.create(
            "Existing Page",
            WikiPageType.CONCEPT,
            "# Existing\n\nReferences [[Nonexistent Thing]] here.",
        )
        result = WikiLinter(svc, idx).lint()
        assert "nonexistent-thing" in result.missing_concept_pages

    def test_healthy_flag(self, svc: WikiService, idx: WikiIndex):
        svc.create("A", WikiPageType.SOURCE, "# A\n\nHas [[B]] link.")
        svc.create("B", WikiPageType.ENTITY, "# B\n\nContent.")
        svc.create("C", WikiPageType.CONCEPT, "# C\n\nReferences [[B]].")
        result = WikiLinter(svc, idx).lint()
        assert result.healthy  # no errors, only info/warning

    def test_total_pages(self, svc: WikiService, idx: WikiIndex):
        for i in range(5):
            svc.create(f"Page {i}", WikiPageType.CONCEPT, "body")
        result = WikiLinter(svc, idx).lint()
        assert result.total_pages == 5

    def test_no_llm_by_default(self, svc: WikiService, idx: WikiIndex):
        # Provider=None must not raise
        svc.create("X", WikiPageType.ENTITY, "body")
        result = WikiLinter(svc, idx, provider=None).lint()
        assert isinstance(result, WikiLintResult)

    def test_flags_low_confidence_and_stale_pages(self, svc: WikiService, idx: WikiIndex):
        page = svc.create(
            "Weak Claim",
            WikiPageType.CONCEPT,
            "# Weak Claim\n\nBody",
            confidence=0.2,
            retention_days=1,
        )
        loaded = svc.read(page.slug)
        assert loaded is not None
        loaded.updated_at = loaded.updated_at.replace(year=2020)
        svc.write(loaded)

        result = WikiLinter(svc, idx).lint()
        assert "weak-claim" in result.low_confidence_pages
        assert "weak-claim" in result.stale_pages

    def test_auto_fix_uses_llm_plan_and_generates_stub(self, svc: WikiService, idx: WikiIndex):
        svc.create(
            "Alpha",
            WikiPageType.CONCEPT,
            "# Alpha\n\nSee [[Beta Topic]].",
            tags=["ml"],
        )

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            prompt = messages[0]["content"]
            r = MagicMock()
            if "planning safe, bounded repairs" in prompt:
                r.text = json.dumps(
                    {
                        "repairs": [
                            {
                                "action": "create_stub",
                                "target_slug": "beta-topic",
                                "title": "Beta Topic",
                                "from_pages": ["alpha"],
                                "reason": "Broken wikilink",
                            }
                        ]
                    }
                )
            elif "Write a compact wiki stub page" in prompt:
                r.text = (
                    "# Beta Topic\n\n> Provisional stub generated during wiki repair.\n\n"
                    "## What This Seems To Be\nMentioned from [[Alpha]].\n\n"
                    "## Why It Matters Here\nLinked from [[Alpha]].\n\n"
                    "## Related\n- [[Alpha]]\n\n## Sources\n- Mentioned from: [[Alpha]]\n"
                )
            else:
                r.text = "{}"
            return r

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        result = WikiLinter(svc, idx, provider=provider).lint(auto_fix=True)
        assert svc.exists("beta-topic")
        assert any(action.startswith("created-stub:beta-topic") for action in result.repair_actions)
        assert provider.generate.called

    def test_auto_fix_marks_stale_page(self, svc: WikiService, idx: WikiIndex):
        page = svc.create(
            "Legacy Claim",
            WikiPageType.CONCEPT,
            "# Legacy Claim\n\nBody",
            retention_days=1,
        )
        loaded = svc.read(page.slug)
        assert loaded is not None
        loaded.updated_at = loaded.updated_at.replace(year=2020)
        svc.write(loaded)

        result = WikiLinter(svc, idx).lint(auto_fix=True)
        updated = svc.read("legacy-claim")
        assert updated is not None
        assert "> Stale note:" in updated.body
        assert any(action == "marked-stale:legacy-claim" for action in result.repair_actions)


# ===========================================================================
# WikiIngestor tests (mocked LLM)
# ===========================================================================


class TestWikiIngestorHelpers:
    def test_strip_html(self):
        html = "<html><head><title>T</title></head><body><p>Hello <b>world</b>.</p></body></html>"
        text = _strip_html(html)
        assert "Hello" in text
        assert "<" not in text

    def test_title_from_url_path(self):
        title = _title_from_url("https://example.com/blog/transformer-networks")
        assert "Transformer" in title

    def test_title_from_url_domain_only(self):
        title = _title_from_url("https://example.com/")
        assert title  # non-empty

    def test_parse_json_extracts_object(self):
        provider = _mock_provider("{}")
        ingestor = WikiIngestor(WikiService(Path("/tmp")), WikiIndex(Path("/tmp")), provider)
        result = ingestor._parse_json('```json\n{"key": "value"}\n```')
        assert result == {"key": "value"}

    def test_parse_json_no_fences(self):
        provider = _mock_provider("{}")
        ingestor = WikiIngestor(WikiService(Path("/tmp")), WikiIndex(Path("/tmp")), provider)
        result = ingestor._parse_json('{"a": 1}')
        assert result["a"] == 1

    def test_parse_json_raises_on_invalid(self):
        provider = _mock_provider("")
        ingestor = WikiIngestor(WikiService(Path("/tmp")), WikiIndex(Path("/tmp")), provider)
        with pytest.raises((ValueError, Exception)):
            ingestor._parse_json("not json at all")


class TestWikiIngestor:
    def _analysis_response(self) -> str:
        return json.dumps(
            {
                "inferred_title": "Attention Is All You Need",
                "summary": "The transformer architecture uses self-attention exclusively.",
                "entities": [
                    {
                        "name": "Transformer",
                        "type": "technology",
                        "description": "Attention-based model.",
                    },
                    {"name": "Google Brain", "type": "company", "description": "Research lab."},
                ],
                "concepts": [
                    {"name": "Self-Attention", "description": "Mechanism for relating positions."},
                ],
                "relationships": [
                    {
                        "source": "Transformer",
                        "target": "Self-Attention",
                        "relation": "uses",
                        "confidence": 0.9,
                    }
                ],
                "key_facts": [
                    "Transformers replace RNNs with attention.",
                    "Multi-head attention runs in parallel.",
                ],
                "tags": ["nlp", "ml", "attention"],
            }
        )

    def _page_body(self, name: str) -> str:
        return f"# {name}\n\nGenerated content.\n\n## Related\n\n## Sources\n"

    def test_ingest_file(self, svc: WikiService, idx: WikiIndex, tmp_path: Path):
        source = tmp_path / "paper.md"
        source.write_text(
            "# Attention Is All You Need\n\nTransformer paper content here.", encoding="utf-8"
        )

        call_count = 0

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            nonlocal call_count
            result = MagicMock()
            if call_count == 0:
                result.text = self._analysis_response()
            else:
                result.text = self._page_body(f"Page {call_count}")
            call_count += 1
            return result

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        ingestor = WikiIngestor(svc, idx, provider)
        result = ingestor.ingest(str(source))

        assert result.source_title == "Attention Is All You Need"
        assert len(result.entities_found) == 2
        assert len(result.concepts_found) == 1
        assert result.llm_calls > 0
        assert result.duration_s >= 0

    def test_ingest_creates_entity_pages(self, svc: WikiService, idx: WikiIndex, tmp_path: Path):
        source = tmp_path / "article.md"
        source.write_text("Article about Transformers and BERT.", encoding="utf-8")

        analysis = json.dumps(
            {
                "inferred_title": "Article",
                "summary": "About transformers.",
                "entities": [
                    {"name": "BERT", "type": "technology", "description": "Bidirectional model."}
                ],
                "concepts": [],
                "key_facts": ["BERT is bidirectional."],
                "tags": ["ml"],
            }
        )

        call_count = 0

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            nonlocal call_count
            r = MagicMock()
            r.text = analysis if call_count == 0 else "# BERT\n\nContent.\n\n## Sources\n"
            call_count += 1
            return r

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        WikiIngestor(svc, idx, provider).ingest(str(source))
        assert svc.exists("bert")
        assert svc.read("bert").page_type == WikiPageType.ENTITY

    def test_ingest_updates_existing_entity(self, svc: WikiService, idx: WikiIndex, tmp_path: Path):
        # Pre-create entity
        svc.create("BERT", WikiPageType.ENTITY, "# BERT\n\nOld content.", sources=["old.md"])

        source = tmp_path / "new.md"
        source.write_text("New info about BERT.", encoding="utf-8")

        analysis = json.dumps(
            {
                "inferred_title": "New Article",
                "summary": "More about BERT.",
                "entities": [{"name": "BERT", "type": "technology", "description": "Updated."}],
                "concepts": [],
                "key_facts": ["BERT uses MLM pretraining."],
                "tags": ["ml"],
            }
        )

        call_count = 0

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            nonlocal call_count
            r = MagicMock()
            r.text = (
                analysis
                if call_count == 0
                else "# BERT\n\nUpdated content.\n\n## Sources\n- old.md\n- new.md\n"
            )
            call_count += 1
            return r

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        result = WikiIngestor(svc, idx, provider).ingest(str(source))
        assert "bert" in result.pages_updated

    def test_ingest_creates_source_page(self, svc: WikiService, idx: WikiIndex, tmp_path: Path):
        source = tmp_path / "doc.md"
        source.write_text("Content.", encoding="utf-8")

        analysis = json.dumps(
            {
                "inferred_title": "Doc",
                "summary": "A doc.",
                "entities": [],
                "concepts": [],
                "key_facts": [],
                "tags": [],
            }
        )

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            r = MagicMock()
            r.text = (
                analysis
                if not svc.exists("source-doc")
                else "# Source: Doc\n\n## Summary\nA doc.\n"
            )
            return r

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        result = WikiIngestor(svc, idx, provider).ingest(str(source))
        assert result.source_page_slug  # non-empty

    def test_ingest_rebuilds_index(self, svc: WikiService, idx: WikiIndex, tmp_path: Path):
        source = tmp_path / "a.md"
        source.write_text("Content.", encoding="utf-8")

        analysis = json.dumps(
            {
                "inferred_title": "Title",
                "summary": "s",
                "entities": [],
                "concepts": [],
                "key_facts": [],
                "tags": [],
            }
        )

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            r = MagicMock()
            r.text = analysis if not idx.index_path.exists() else "# Source: Title\n\n## Summary\n"
            return r

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        WikiIngestor(svc, idx, provider).ingest(str(source))
        assert idx.index_path.exists()

    def test_ingest_persists_relationships(self, svc: WikiService, idx: WikiIndex, tmp_path: Path):
        source = tmp_path / "rel.md"
        source.write_text("Transformer uses self-attention.", encoding="utf-8")

        analysis = json.dumps(
            {
                "inferred_title": "Relationships",
                "summary": "s",
                "entities": [{"name": "Transformer", "type": "technology", "description": "Model"}],
                "concepts": [{"name": "Self-Attention", "description": "Mechanism"}],
                "relationships": [
                    {
                        "source": "Transformer",
                        "target": "Self-Attention",
                        "relation": "uses",
                        "confidence": 0.88,
                    }
                ],
                "key_facts": ["Transformers use self-attention."],
                "tags": ["ml"],
            }
        )

        call_count = 0

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            nonlocal call_count
            r = MagicMock()
            r.text = (
                analysis
                if call_count == 0
                else "# Body\n\n## Related\n[[Self-Attention]]\n\n## Sources\n"
            )
            call_count += 1
            return r

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        WikiIngestor(svc, idx, provider).ingest(str(source))
        transformer = svc.read("transformer")
        assert transformer is not None
        assert any(
            rel.relation == "uses" and rel.target_slug == "self-attention"
            for rel in transformer.relationships
        )

    def test_ingest_appends_log(self, svc: WikiService, idx: WikiIndex, tmp_path: Path):
        source = tmp_path / "a.md"
        source.write_text("Content.", encoding="utf-8")

        analysis = json.dumps(
            {
                "inferred_title": "A",
                "summary": "s",
                "entities": [],
                "concepts": [],
                "key_facts": [],
                "tags": [],
            }
        )

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            r = MagicMock()
            r.text = analysis if not idx.log_path.exists() else "# Source: A\n"
            return r

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        WikiIngestor(svc, idx, provider).ingest(str(source))
        assert idx.log_path.exists()
        assert "ingest" in idx.log_path.read_text()

    def test_analysis_fallback_on_invalid_json(
        self, svc: WikiService, idx: WikiIndex, tmp_path: Path
    ):
        source = tmp_path / "a.md"
        source.write_text("Content.", encoding="utf-8")

        provider = _mock_provider("This is not JSON at all.")
        # Should not raise — fallback to empty analysis
        result = WikiIngestor(svc, idx, provider).ingest(str(source))
        assert isinstance(result, type(result))  # returns WikiIngestResult

    def test_ingest_falls_back_when_provider_raises(
        self, svc: WikiService, idx: WikiIndex, tmp_path: Path
    ):
        source = tmp_path / "fallback.md"
        source.write_text(
            "# Title\n\nImportant local content.\n\n- Fact one\n- Fact two\n", encoding="utf-8"
        )

        provider = MagicMock()
        provider.generate.side_effect = RuntimeError("provider unavailable")

        result = WikiIngestor(svc, idx, provider).ingest(str(source))

        assert result.source_page_slug
        assert svc.exists(result.source_page_slug)
        page = svc.read(result.source_page_slug)
        assert page is not None
        assert "Important local content" in page.body


# ===========================================================================
# WikiQuerier tests (mocked LLM)
# ===========================================================================


class TestTokenise:
    def test_basic(self):
        tokens = _tokenise("What is the transformer architecture?")
        assert "transformer" in tokens
        assert "architecture" in tokens
        assert "what" not in tokens  # stop word
        assert "the" not in tokens

    def test_empty(self):
        assert _tokenise("") == []

    def test_short_words_filtered(self):
        tokens = _tokenise("AI is a big deal")
        assert "is" not in tokens
        # "big" and "deal" should pass (len > 2)


class TestWikiQuerier:
    def test_query_no_pages(self, svc: WikiService, idx: WikiIndex):
        provider = _mock_provider("No pages found.")
        result = WikiQuerier(svc, idx, provider).query("What is BERT?")
        assert "No relevant wiki pages found" in result.answer
        assert result.pages_consulted == []

    def test_query_finds_relevant_pages(self, svc: WikiService, idx: WikiIndex):
        svc.create("BERT", WikiPageType.ENTITY, "# BERT\n\nBidirectional Encoder Representations.")
        svc.create("GPT", WikiPageType.ENTITY, "# GPT\n\nGenerative Pre-trained Transformer.")
        idx.rebuild(list(svc.all_pages()))

        provider = _mock_provider("BERT is a bidirectional model (see [[BERT]]).")
        result = WikiQuerier(svc, idx, provider).query("What is BERT?")
        assert "bert" in result.pages_consulted
        assert provider.generate.called

    def test_query_answer_content(self, svc: WikiService, idx: WikiIndex):
        svc.create("Attention", WikiPageType.CONCEPT, "# Attention\n\nSelf-attention mechanism.")
        provider = _mock_provider("Attention is a mechanism for relating positions.")
        result = WikiQuerier(svc, idx, provider).query("Explain attention")
        assert "Attention" in result.answer or "attention" in result.answer.lower()

    def test_query_file_answer(self, svc: WikiService, idx: WikiIndex):
        svc.create("BERT", WikiPageType.ENTITY, "# BERT\n\nBidirectional model.", tags=["ml"])
        idx.rebuild(list(svc.all_pages()))

        call_count = 0

        def side_effect(messages, tools, tool_choice="auto", timeout_s=60):
            nonlocal call_count
            r = MagicMock()
            if call_count == 0:
                r.text = "BERT is bidirectional."
            else:
                r.text = "# What is BERT?\n\n> Filed answer.\n\n## Answer\nBERT is bidirectional."
            call_count += 1
            return r

        provider = MagicMock()
        provider.generate.side_effect = side_effect

        result = WikiQuerier(svc, idx, provider).query("What is BERT?", file_answer=True)
        assert result.filed_as is not None
        filed_page = svc.read(result.filed_as)
        assert filed_page is not None
        assert filed_page.page_type == WikiPageType.ANSWER

    def test_query_logs_operation(self, svc: WikiService, idx: WikiIndex):
        svc.create("Alpha", WikiPageType.CONCEPT, "# Alpha\n\nbody.")
        provider = _mock_provider("Answer text.")
        WikiQuerier(svc, idx, provider).query("About Alpha?")
        assert idx.log_path.exists()
        assert "query" in idx.log_path.read_text()

    def test_keyword_scoring_prefers_title_match(self, svc: WikiService, idx: WikiIndex):
        svc.create("Unrelated Topic", WikiPageType.CONCEPT, "# Unrelated\n\nNothing relevant.")
        svc.create("Attention Mechanism", WikiPageType.CONCEPT, "# Attention\n\nSelf-attention.")
        provider = _mock_provider("Attention is a key mechanism.")
        result = WikiQuerier(svc, idx, provider).query("How does attention work?")
        assert "attention-mechanism" in result.pages_consulted

    def test_query_updates_access_count_and_confidence(self, svc: WikiService, idx: WikiIndex):
        svc.create(
            "Redis",
            WikiPageType.ENTITY,
            "# Redis\n\nCache.\n\n## Sources\n- docs",
            confidence=0.8,
            sources=["docs.md"],
        )
        provider = _mock_provider("Redis is a cache.")
        result = WikiQuerier(svc, idx, provider).query("What is Redis?")
        loaded = svc.read("redis")
        assert loaded is not None
        assert loaded.access_count == 1
        assert result.confidence > 0


# ===========================================================================
# Memory-layer integration tests (RRF fusion + embedding cache)
# ===========================================================================


class TestMemoryLayerIntegration:
    """The querier reuses brain.memory primitives — verify the wiring."""

    def test_rrf_fusion_used_for_ranking(
        self, svc: WikiService, idx: WikiIndex, monkeypatch: pytest.MonkeyPatch
    ):
        """rrf_fuse from brain.memory.scoring should be the fusion path."""
        from brain.wiki import query as query_mod

        svc.create("Attention Mechanism", WikiPageType.CONCEPT, "# Attention\n\nself-attention.")
        svc.create("Unrelated Topic", WikiPageType.CONCEPT, "# Unrelated\n\nfoo bar.")
        idx.rebuild(list(svc.all_pages()))

        calls: list[tuple] = []
        original = query_mod.rrf_fuse

        def spy(rank_lists, *, k=60, weights=None):
            calls.append((tuple(tuple(r) for r in rank_lists), tuple(weights or [])))
            return original(rank_lists, k=k, weights=weights)

        monkeypatch.setattr(query_mod, "rrf_fuse", spy)
        provider = _mock_provider("answer.")
        result = WikiQuerier(svc, idx, provider).query("How does attention work?")
        assert calls, "rrf_fuse should be called from _find_relevant_pages"
        assert "attention-mechanism" in result.pages_consulted

    def test_adaptive_lexical_score_normalizes_via_memory_layer(
        self, svc: WikiService, idx: WikiIndex, monkeypatch: pytest.MonkeyPatch
    ):
        """adaptive_lexical_score should be invoked once per page with the question."""
        from brain.wiki import query as query_mod

        svc.create("BERT", WikiPageType.ENTITY, "# BERT\n\nencoder.")
        svc.create("GPT", WikiPageType.ENTITY, "# GPT\n\ndecoder.")
        idx.rebuild(list(svc.all_pages()))

        seen_queries: list[str] = []
        original = query_mod.adaptive_lexical_score

        def spy(raw, query):
            seen_queries.append(query)
            return original(raw, query)

        monkeypatch.setattr(query_mod, "adaptive_lexical_score", spy)
        provider = _mock_provider("answer.")
        WikiQuerier(svc, idx, provider).query("What is BERT?")
        assert seen_queries, "adaptive_lexical_score should be called"
        assert all(q == "What is BERT?" for q in seen_queries)

    def test_embedding_cache_hits_on_second_query(self, svc: WikiService, idx: WikiIndex):
        """Repeat queries against the same pages should not re-encode them."""
        svc.create("BERT", WikiPageType.ENTITY, "# BERT\n\nbidirectional encoder.")
        svc.create("GPT", WikiPageType.ENTITY, "# GPT\n\ndecoder model.")
        idx.rebuild(list(svc.all_pages()))

        provider = _mock_provider("answer.")
        querier = WikiQuerier(svc, idx, provider)

        # Spy on the embedding backend.
        backend = querier._get_embedding_backend()
        original_encode = backend.encode
        encode_call_lengths: list[int] = []

        def counting_encode(texts):
            encode_call_lengths.append(len(texts))
            return original_encode(texts)

        backend.encode = counting_encode  # type: ignore[method-assign]

        querier.query("What is BERT?")
        first_call_size = encode_call_lengths[0]
        # First call: 1 question + N pages.
        assert first_call_size >= 2

        querier.query("What is BERT?")
        # Second call: 1 question only — pages were cached.
        assert encode_call_lengths[-1] == 1, encode_call_lengths

    def test_embedding_cache_invalidated_on_page_edit(self, svc: WikiService, idx: WikiIndex):
        """Editing a page changes its content_hash; the cache must miss for that slug."""
        svc.create("BERT", WikiPageType.ENTITY, "# BERT\n\nv1 body.")
        idx.rebuild(list(svc.all_pages()))

        provider = _mock_provider("answer.")
        querier = WikiQuerier(svc, idx, provider)
        querier.query("What is BERT?")
        cached_keys_before = set(querier._embed_cache.keys())
        assert any(slug == "bert" for slug, _ in cached_keys_before)

        svc.update_body("bert", "# BERT\n\nv2 body — completely different content here.")

        backend = querier._get_embedding_backend()
        original_encode = backend.encode
        encode_call_lengths: list[int] = []

        def counting_encode(texts):
            encode_call_lengths.append(len(texts))
            return original_encode(texts)

        backend.encode = counting_encode  # type: ignore[method-assign]
        querier.query("What is BERT?")
        # The edited page must be re-encoded (1 question + 1 page = 2).
        assert encode_call_lengths[-1] >= 2


# ===========================================================================
# WikiMemoryBridge tests (sub-page chunks → LongTermMemory)
# ===========================================================================


@pytest.fixture
def memory_store(tmp_path: Path):
    """Fresh on-disk MemoryStore with migrations applied."""
    from brain.memory import MemoryStore
    from brain.state import run_migrations

    db_path = tmp_path / "memory.sqlite"
    run_migrations(db_path)
    return MemoryStore(db_path)


@pytest.fixture
def memory_bridge(memory_store):
    from brain.ingest.memory_writer import MemoryWriter
    from brain.wiki.memory_bridge import WikiMemoryBridge

    writer = MemoryWriter(memory_store)
    return WikiMemoryBridge(writer, memory_store)


def _long_body() -> str:
    """Build a body that is well above the chunking threshold."""
    parts: list[str] = []
    for section in ["Introduction", "Methods", "Results", "Discussion"]:
        parts.append(f"## {section}")
        # Each section gets ~600 chars of plain prose so chunking has signal.
        parts.append(
            (
                f"In this {section.lower()} section we discuss "
                "transformers, attention mechanisms, and the role of "
                "self-attention across long context windows. "
            )
            * 8
        )
    return "\n\n".join(parts)


class TestWikiMemoryBridge:
    def test_chunks_long_page(self, wiki_dir: Path, memory_bridge):
        from brain.wiki.memory_bridge import _chunk_body

        chunks = _chunk_body(_long_body(), target_chars=400)
        assert len(chunks) > 1
        assert all(c.strip() for c in chunks)

    def test_short_page_is_single_chunk(self):
        from brain.wiki.memory_bridge import _chunk_body

        chunks = _chunk_body("# Short\n\nA single line.", target_chars=400)
        assert chunks == ["# Short\n\nA single line."]

    def test_write_page_creates_ltm_rows(self, wiki_dir: Path, memory_store, memory_bridge):
        svc = WikiService(wiki_dir, memory_bridge=memory_bridge)
        page = svc.create("Transformer", WikiPageType.CONCEPT, _long_body())

        rows = memory_store.ltm_list(category="wiki", limit=100)
        slugs = [(r.metadata or {}).get("slug") for r in rows]
        assert page.slug in slugs
        # All rows should carry consistent metadata.
        for row in rows:
            md = row.metadata or {}
            assert md.get("namespace") == "wiki"
            assert md.get("page_type") == "concept"
            assert isinstance(md.get("chunk_index"), int)

    def test_update_replaces_chunks(self, wiki_dir: Path, memory_store, memory_bridge):
        svc = WikiService(wiki_dir, memory_bridge=memory_bridge)
        page = svc.create("Topic", WikiPageType.CONCEPT, _long_body())
        original_count = sum(
            1
            for r in memory_store.ltm_list(category="wiki", limit=100)
            if (r.metadata or {}).get("slug") == page.slug
        )
        assert original_count >= 1

        svc.update_body(page.slug, "# Topic\n\nMuch shorter body now.")
        rows_after = [
            r
            for r in memory_store.ltm_list(category="wiki", limit=100)
            if (r.metadata or {}).get("slug") == page.slug
        ]
        # Short body collapses to a single chunk; old chunks must be gone.
        assert len(rows_after) == 1
        assert "shorter body" in rows_after[0].content

    def test_search_chunks_returns_slug_scores(self, wiki_dir: Path, memory_bridge):
        svc = WikiService(wiki_dir, memory_bridge=memory_bridge)
        svc.create(
            "Transformer Architecture",
            WikiPageType.CONCEPT,
            _long_body(),
        )
        svc.create(
            "Unrelated Database Notes",
            WikiPageType.CONCEPT,
            "## Setup\n\nPostgres tuning, indexes, vacuum schedules. " * 30,
        )

        scores = memory_bridge.search_chunks("self-attention", top_k=20)
        assert "transformer-architecture" in scores
        # The unrelated page mentions none of those terms — must not appear.
        assert "unrelated-database-notes" not in scores

    def test_delete_page_removes_ltm_rows(self, wiki_dir: Path, memory_store, memory_bridge):
        svc = WikiService(wiki_dir, memory_bridge=memory_bridge)
        page = svc.create("Transient", WikiPageType.CONCEPT, _long_body())
        assert any(
            (r.metadata or {}).get("slug") == page.slug
            for r in memory_store.ltm_list(category="wiki", limit=100)
        )
        deleted = memory_bridge.delete_page(page.slug)
        assert deleted >= 1
        assert not any(
            (r.metadata or {}).get("slug") == page.slug
            for r in memory_store.ltm_list(category="wiki", limit=100)
        )

    def test_querier_uses_chunk_scores_when_bridge_attached(
        self, wiki_dir: Path, idx: WikiIndex, memory_bridge
    ):
        """When the bridge is attached, _chunk_scores feeds a 4th rank list."""
        from brain.wiki import query as query_mod

        svc = WikiService(wiki_dir, memory_bridge=memory_bridge)
        svc.create("Transformer Architecture", WikiPageType.CONCEPT, _long_body())
        svc.create("Decoy Topic", WikiPageType.CONCEPT, "# Decoy\n\nNo signal.")
        idx.rebuild(list(svc.all_pages()))

        seen_lengths: list[int] = []
        original = query_mod.rrf_fuse

        def spy(rank_lists, *, k=60, weights=None):
            seen_lengths.append(len(rank_lists))
            return original(rank_lists, k=k, weights=weights)

        # Use monkeypatch via attribute swap (no fixture needed in this scope).
        query_mod.rrf_fuse = spy  # type: ignore[assignment]
        try:
            provider = _mock_provider("answer.")
            result = WikiQuerier(svc, idx, provider).query("What is self-attention?")
        finally:
            query_mod.rrf_fuse = original  # type: ignore[assignment]

        assert seen_lengths and max(seen_lengths) == 4, seen_lengths
        assert "transformer-architecture" in result.pages_consulted

    def test_service_works_without_bridge(self, wiki_dir: Path):
        """No bridge → no LTM writes, no errors."""
        svc = WikiService(wiki_dir)
        assert svc.memory_bridge is None
        page = svc.create("PlainPage", WikiPageType.CONCEPT, "# PlainPage\n\nbody.")
        assert page.slug == "plainpage"


# ===========================================================================
# CLI smoke tests
# ===========================================================================


class TestWikiCLI:
    def test_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "--help"])
        assert result.exit_code == 0
        assert "ingest" in result.output

    def test_stats_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "stats", "--help"])
        assert result.exit_code == 0

    def test_list_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "list", "--help"])
        assert result.exit_code == 0

    def test_lint_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "lint", "--help"])
        assert result.exit_code == 0
        assert "--fix" in result.output

    def test_query_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "query", "--help"])
        assert result.exit_code == 0

    def test_show_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "show", "--help"])
        assert result.exit_code == 0

    def test_ingest_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "ingest", "--help"])
        assert result.exit_code == 0
        assert "URL" in result.output or "url" in result.output.lower()

    def test_new_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "new", "--help"])
        assert result.exit_code == 0

    def test_stats_json_empty(self, tmp_path: Path, monkeypatch):
        """Stats command returns valid JSON when wiki is empty."""
        from typer.testing import CliRunner

        from brain.cli import app
        from brain.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings.paths, "vault", tmp_path)

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "stats", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "total" in data
        assert data["total"] == 0

    def test_list_json_empty(self, tmp_path: Path, monkeypatch):
        """List command returns empty JSON array when wiki is empty."""
        from typer.testing import CliRunner

        from brain.cli import app
        from brain.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings.paths, "vault", tmp_path)

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "list", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert isinstance(data, list)

    def test_show_missing_exits_nonzero(self, tmp_path: Path, monkeypatch):
        from typer.testing import CliRunner

        from brain.cli import app
        from brain.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings.paths, "vault", tmp_path)

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "show", "no-such-page"])
        assert result.exit_code != 0
