"""Tests for ingest-time chunk quality scoring."""

from __future__ import annotations

from brain.ingest.quality import score_chunk, score_chunk_detailed


class TestQualityScoring:
    def test_empty_text_scores_zero(self):
        assert score_chunk("") == 0.0
        assert score_chunk("   \n\n   ") == 0.0

    def test_high_quality_prose_scores_high(self):
        text = (
            "The migration plan covers three phases. First, we provision the "
            "new database with the same schema as the existing one. Second, "
            "we replicate writes to both stores while continuing reads from "
            "the old database. Third, we cut reads over once replication "
            "lag falls below the agreed threshold."
        )
        assert score_chunk(text) >= 0.85

    def test_short_chunk_scores_lower(self):
        assert score_chunk("ok") < 0.3
        assert score_chunk("yes") < 0.3

    def test_very_short_but_clean_phrase_still_low(self):
        assert score_chunk("hi") < 0.3

    def test_link_heavy_nav_menu_scores_low(self):
        nav = (
            "[Home](/home) [Docs](/docs) [API](/api) [Blog](/blog) "
            "[Pricing](/pricing) [Login](/login) [Sign up](/signup) "
            "[Contact](/contact) [About](/about) [Careers](/careers)"
        )
        assert score_chunk(nav) < 0.5

    def test_repeated_lines_score_low(self):
        repeated = "\n".join(["TODO: fix this"] * 10)
        assert score_chunk(repeated) < 0.5

    def test_all_caps_header_block_scores_low(self):
        caps = "INSTALLATION AND USAGE INSTRUCTIONS FOR ADVANCED USERS"
        assert score_chunk(caps) < 0.7

    def test_score_in_unit_range(self):
        # Random sample of chunk shapes — all must be in [0, 1].
        samples = [
            "",
            "x",
            "Hello world.",
            "A paragraph of normal prose with several words and ideas.",
            "**Bold** and _italic_ markdown text.",
            "1234567890" * 50,
            "[link](url) " * 30,
            "import x\nfrom y import z\nclass A:\n    pass",
        ]
        for s in samples:
            score = score_chunk(s)
            assert 0.0 <= score <= 1.0, f"Out of range: {score} for {s[:40]!r}"

    def test_detailed_signal_includes_features(self):
        sig = score_chunk_detailed("Real prose paragraph that scores well.")
        assert 0.0 <= sig.score <= 1.0
        assert sig.length_score > 0
        assert sig.alpha_density > 0


class TestChunkIntegration:
    def test_chunk_quality_score_property(self, tmp_path):
        from brain.ingest.chunker import Chunk

        c = Chunk(
            content=(
                "A paragraph of substantive prose with several distinct "
                "sentences and varied vocabulary. The score should be high."
            ),
            source_path=tmp_path / "a.md",
        )
        assert 0.0 <= c.quality_score <= 1.0
        assert c.quality_score > 0.7

    def test_chunk_low_quality_short_text(self, tmp_path):
        from brain.ingest.chunker import Chunk

        c = Chunk(content="ok", source_path=tmp_path / "a.md")
        assert c.quality_score < 0.3
