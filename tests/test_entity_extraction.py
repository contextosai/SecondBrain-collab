"""Tests for ingest-time entity + relation extraction."""

from __future__ import annotations

from pathlib import Path

from brain.ingest.entities import extract_entities, extract_relations


class TestEntityExtraction:
    def test_empty_text_yields_no_entities(self):
        assert extract_entities("") == []
        assert extract_entities("   \n\n   ") == []

    def test_single_lowercase_sentence_yields_no_entities(self):
        # All lowercase prose has no proper nouns.
        assert extract_entities("the quick brown fox jumps over the lazy dog") == []

    def test_proper_noun_phrase_extracted(self):
        ents = extract_entities("Acme is a travel platform.")
        assert "acme" in ents

    def test_multi_word_proper_noun_phrase(self):
        ents = extract_entities("New York City is large. Phase Three begins soon.")
        # Multi-word phrases captured
        assert any("new york" in e for e in ents)
        assert any("phase three" in e for e in ents)

    def test_url_extracted(self):
        ents = extract_entities("See https://example.com/docs for details.")
        assert any("example.com" in e for e in ents)

    def test_dotted_code_identifier_extracted(self):
        ents = extract_entities("Use brain.memory.promotion to evaluate.")
        assert "brain.memory.promotion" in ents

    def test_issue_ref_extracted(self):
        ents = extract_entities("Tracked in #1234 since last week.")
        assert "#1234" in ents

    def test_stoplist_excludes_sentence_starters(self):
        # "The" alone shouldn't make it through.
        ents = extract_entities("The plan is solid. The team agrees.")
        # No single-word "the" entity
        assert "the" not in ents

    def test_dedup_lowercases_and_dedupes(self):
        ents = extract_entities("Acme launched. Acme is great.")
        # Single occurrence of the lowercased form
        assert ents.count("acme") == 1

    def test_first_occurrence_order(self):
        ents = extract_entities("Alpha is first. Beta is second. Gamma is third.")
        # Order preserved in detection order.
        assert ents.index("alpha") < ents.index("beta") < ents.index("gamma")


class TestRelationExtraction:
    def test_no_relations_with_one_entity(self):
        rels = extract_relations("Only Alpha appears here.")
        assert rels == []

    def test_co_occurrence_relation(self):
        rels = extract_relations("Alpha and Beta were both reviewed.")
        assert len(rels) >= 1
        triples = [r.to_tuple() for r in rels]
        # At least one direction of (alpha, _, beta) or (beta, _, alpha)
        assert any("alpha" in (s, o) and "beta" in (s, o) for (s, _, o) in triples)

    def test_verb_predicate_extraction(self):
        rels = extract_relations("Acme uses Antahkarana for memory.")
        triples = [r.to_tuple() for r in rels]
        # The predicate should include "uses" since Acme uses Antahkarana
        assert any(
            "acme" in s and "antahkarana" in o and "uses" in p for (s, p, o) in triples
        )

    def test_pairs_dedup_per_direction(self):
        rels = extract_relations("Alpha and Beta. Alpha and Beta again. Alpha and Beta finally.")
        triples = {r.to_tuple() for r in rels}
        # Same direction shouldn't double-count
        assert len([t for t in triples if t[0] == "alpha" and t[2] == "beta"]) <= 1


class TestChunkIntegration:
    def test_chunk_entities_property(self, tmp_path: Path):
        from brain.ingest.chunker import Chunk

        c = Chunk(
            content=(
                "Acme is a travel platform that integrates with Antahkarana "
                "for personalised search. The Phase 3 rollout begins next month."
            ),
            source_path=tmp_path / "doc.md",
        )
        ents = c.entities
        assert "acme" in ents
        assert "antahkarana" in ents

    def test_chunk_relations_property(self, tmp_path: Path):
        from brain.ingest.chunker import Chunk

        c = Chunk(
            content="Acme uses Antahkarana for memory routing.",
            source_path=tmp_path / "doc.md",
        )
        rels = c.relations
        assert len(rels) >= 1
        # Ensure tuples (str, str, str)
        for s, p, o in rels:
            assert isinstance(s, str) and isinstance(p, str) and isinstance(o, str)

    def test_low_quality_chunks_skip_entity_extraction(self, tmp_path: Path):
        from brain.ingest.chunker import Chunk

        # Very short chunk → low quality_score → skip extraction
        c = Chunk(content="ok", source_path=tmp_path / "doc.md")
        assert c.entities == []
        assert c.relations == []
