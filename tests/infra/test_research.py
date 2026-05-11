"""Tests for the research module (brief + prototype workflows)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brain.research.brief import BriefBuilder, render_brief_markdown
from brain.research.models import (
    BriefCluster,
    BriefItem,
    CompetitiveDelta,
    DailyBrief,
    PrototypeArtifact,
    PrototypeExtraction,
    SourceItem,
    SpikeMilestone,
    SpikePlan,
    StackFitAnalysis,
)
from brain.research.prototype import PrototypeBuilder
from brain.research.sources import (
    SourceFetcher,
    deduplicate_items,
    normalize_items,
)

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_provider():
    """Create a mock LLM provider that returns valid JSON."""
    provider = MagicMock()
    return provider


@pytest.fixture
def mock_event_log():
    return MagicMock()


@pytest.fixture
def local_source_dir(tmp_path):
    """Create a temp dir with markdown files for local source testing."""
    (tmp_path / "note1.md").write_text("# AI Agents\nNew agent framework released.\n")
    (tmp_path / "note2.md").write_text("# Privacy Update\nGDPR enforcement changes.\n")
    (tmp_path / "note3.md").write_text("# Travel Tech\nBooking API improvements.\n")
    return tmp_path


# ---------------------------------------------------------------------------
# Source normalization & dedup
# ---------------------------------------------------------------------------


class TestSourceNormalization:
    def test_normalize_trims_whitespace(self):
        items = [SourceItem(title="  Hello  ", content="  foo\n\n\n\nbar  ")]
        result = normalize_items(items)
        assert result[0].title == "Hello"
        assert "\n\n\n" not in result[0].content

    def test_normalize_empty_title_gets_default(self):
        items = [SourceItem(title="", content="test")]
        result = normalize_items(items)
        assert result[0].title == "Untitled"


class TestSourceDedup:
    def test_duplicates_removed(self):
        item = SourceItem(title="Same", content="Same content", url="https://x.com")
        items = [item, SourceItem(title="Same", content="Same content", url="https://x.com")]
        result = deduplicate_items(items)
        assert len(result) == 1

    def test_unique_items_preserved(self):
        items = [
            SourceItem(title="A", content="aaa"),
            SourceItem(title="B", content="bbb"),
        ]
        result = deduplicate_items(items)
        assert len(result) == 2


class TestSourceFetcher:
    def test_fetch_local_dir(self, local_source_dir):
        fetcher = SourceFetcher(enable_web=False)
        items = fetcher.fetch_all([str(local_source_dir)])
        assert len(items) == 3
        assert all(i.source_type == "local" for i in items)

    def test_fetch_max_items(self, local_source_dir):
        fetcher = SourceFetcher(enable_web=False)
        items = fetcher.fetch_all([str(local_source_dir)], max_items=2)
        assert len(items) == 2

    def test_web_disabled_skips_urls(self):
        fetcher = SourceFetcher(enable_web=False)
        items = fetcher.fetch_all(["https://example.com/feed.xml"])
        assert len(items) == 0


# ---------------------------------------------------------------------------
# Charter relevance scoring (via clustering)
# ---------------------------------------------------------------------------


class TestClustering:
    def test_cluster_response_always_5(self, mock_provider, mock_event_log):
        """LLM clustering should always produce exactly 5 clusters."""
        # Simulate LLM returning 5 cluster objects
        clusters_json = json.dumps(
            [
                {
                    "label": f"Cluster {i}",
                    "item_indices": [0],
                    "relevance_score": 0.8,
                    "charter_tags": ["agents"],
                }
                for i in range(5)
            ]
        )
        result = MagicMock()
        result.text = clusters_json
        mock_provider.generate.return_value = result

        builder = BriefBuilder(mock_provider, mock_event_log, enable_web=False)
        items = [SourceItem(title="Test", content="Test content")]
        clusters = builder._cluster_items(items, ["agents"])
        assert len(clusters) == 5

    def test_cluster_pads_to_5(self, mock_provider, mock_event_log):
        """If LLM returns fewer than 5 clusters, pad to 5."""
        result = MagicMock()
        result.text = json.dumps(
            [
                {
                    "label": "Only one",
                    "item_indices": [0],
                    "relevance_score": 0.5,
                    "charter_tags": ["eval"],
                }
            ]
        )
        mock_provider.generate.return_value = result

        builder = BriefBuilder(mock_provider, mock_event_log, enable_web=False)
        items = [SourceItem(title="Test", content="Test")]
        clusters = builder._cluster_items(items, ["eval"])
        assert len(clusters) == 5


# ---------------------------------------------------------------------------
# "So what" generation shape
# ---------------------------------------------------------------------------


class TestBulletGeneration:
    def test_bullet_shape(self, mock_provider, mock_event_log):
        """Generated bullets have the expected fields."""
        bullet_json = json.dumps(
            {
                "headline": "Agent Framework 2.0",
                "summary": "New framework released with better tools.",
                "so_what": "Evaluate for SecondBrain agent harness.",
                "confidence": 0.85,
                "citations": ["https://example.com"],
                "charter_tags": ["agents"],
            }
        )
        result = MagicMock()
        result.text = bullet_json
        mock_provider.generate.return_value = result

        builder = BriefBuilder(mock_provider, mock_event_log, enable_web=False)
        clusters = [
            BriefCluster(
                label="Test",
                items=[SourceItem(title="T", content="C", url="https://example.com")],
                relevance_score=0.8,
                charter_tags=["agents"],
            )
        ]
        bullets = builder._generate_bullets(clusters, [], ["agents"])

        assert len(bullets) == 1
        b = bullets[0]
        assert b.headline
        assert b.summary
        assert b.so_what
        assert 0 <= b.confidence <= 1
        assert isinstance(b.citations, list)
        assert isinstance(b.charter_tags, list)


# ---------------------------------------------------------------------------
# Brief artifact creation
# ---------------------------------------------------------------------------


class TestBriefArtifact:
    def test_save_creates_file(self, mock_provider, mock_event_log, tmp_path):
        builder = BriefBuilder(mock_provider, mock_event_log, enable_web=False)
        brief = DailyBrief(
            date="2025-06-15",
            items=[
                BriefItem(
                    headline="Test Headline",
                    summary="Test summary.",
                    so_what="Test impact.",
                    confidence=0.9,
                    citations=["https://example.com"],
                    charter_tags=["agents"],
                )
            ],
            source_count=5,
            charters=["agents"],
        )
        path = builder.save_brief(brief, str(tmp_path))
        assert path.exists()
        assert "2025-06-15" in path.name
        assert "what-matters" in path.name

        content = path.read_text()
        assert "Test Headline" in content
        assert "Test summary" in content
        assert "So what" in content

    def test_render_brief_markdown_structure(self):
        brief = DailyBrief(
            date="2025-06-15",
            items=[
                BriefItem(
                    headline=f"Item {i}", summary=f"Sum {i}", so_what=f"Impact {i}", confidence=0.8
                )
                for i in range(5)
            ],
            delta=CompetitiveDelta(
                new_entries=["Item 1"],
                dropped_entries=["Old item"],
                why_it_matters="Shift in focus.",
            ),
            source_count=10,
            charters=["agents", "eval"],
        )
        md = render_brief_markdown(brief)
        assert "# What Matters" in md
        assert "Item 0" in md
        assert "Item 4" in md
        assert "Competitive Intel Delta" in md
        assert "Shift in focus" in md

    def test_brief_to_dict(self):
        brief = DailyBrief(
            date="2025-06-15",
            items=[BriefItem(headline="H", summary="S", so_what="W", confidence=0.5)],
            source_count=1,
            charters=["agents"],
        )
        d = brief.to_dict()
        assert d["date"] == "2025-06-15"
        assert len(d["items"]) == 1
        assert d["items"][0]["headline"] == "H"

    def test_event_logged_on_save(self, mock_provider, mock_event_log, tmp_path):
        builder = BriefBuilder(mock_provider, mock_event_log, enable_web=False)
        brief = DailyBrief(date="2025-06-15", items=[], source_count=0, charters=[])
        builder.save_brief(brief, str(tmp_path))
        mock_event_log.log_action.assert_called_once()
        call_kwargs = mock_event_log.log_action.call_args
        assert (
            call_kwargs[1]["action_type"] == "research_brief"
            or call_kwargs.kwargs.get("action_type") == "research_brief"
        )


# ---------------------------------------------------------------------------
# Paper-to-prototype extraction shape
# ---------------------------------------------------------------------------


class TestPrototypeExtraction:
    def test_extraction_shape(self, mock_provider, mock_event_log, tmp_path):
        """Extraction returns all expected fields."""
        # Mock all three LLM calls
        extract_resp = MagicMock()
        extract_resp.text = json.dumps(
            {
                "problem": "Improve retrieval accuracy",
                "method": "Use cross-encoder reranking after initial retrieval.",
                "assumptions": ["Embeddings exist"],
                "inputs": ["query", "document corpus"],
                "outputs": ["ranked results"],
                "constraints": ["latency < 200ms"],
            }
        )

        fit_resp = MagicMock()
        fit_resp.text = json.dumps(
            {
                "integration_points": ["retrieve module: add reranker step"],
                "risks": ["Adds latency"],
                "relevant_modules": ["retrieve", "ingest"],
            }
        )

        spike_resp = MagicMock()
        spike_resp.text = json.dumps(
            {
                "timebox": "2 days",
                "milestones": [
                    {
                        "title": "Baseline",
                        "tasks": ["Measure current accuracy"],
                        "acceptance_criteria": ["Baseline recorded"],
                    }
                ],
            }
        )

        mock_provider.generate.side_effect = [extract_resp, fit_resp, spike_resp]

        # Create a local source file
        src = tmp_path / "paper.md"
        src.write_text("# Cross-Encoder Reranking\nImprove retrieval with reranking.\n")

        builder = PrototypeBuilder(mock_provider, mock_event_log)
        artifact = builder.analyze(
            str(src),
            slug="cross-encoder",
            prototypes_dir=str(tmp_path / "prototypes"),
            spikes_dir=str(tmp_path / "spikes"),
        )

        assert artifact.slug == "cross-encoder"
        assert artifact.extraction.problem
        assert artifact.extraction.method
        assert isinstance(artifact.extraction.assumptions, list)
        assert isinstance(artifact.extraction.inputs, list)
        assert isinstance(artifact.extraction.outputs, list)
        assert isinstance(artifact.extraction.constraints, list)
        assert artifact.stack_fit.relevant_modules
        assert artifact.spike_plan is not None
        assert artifact.analysis_path
        assert Path(artifact.analysis_path).exists()


# ---------------------------------------------------------------------------
# Scaffold generation idempotency
# ---------------------------------------------------------------------------


class TestScaffoldGeneration:
    def test_scaffold_creates_files(self, mock_provider, mock_event_log, tmp_path):
        extract_resp = MagicMock()
        extract_resp.text = json.dumps(
            {
                "problem": "P",
                "method": "M",
                "assumptions": [],
                "inputs": [],
                "outputs": [],
                "constraints": [],
            }
        )
        fit_resp = MagicMock()
        fit_resp.text = json.dumps(
            {
                "integration_points": [],
                "risks": [],
                "relevant_modules": [],
            }
        )
        spike_resp = MagicMock()
        spike_resp.text = json.dumps(
            {
                "timebox": "1 day",
                "milestones": [{"title": "M1", "tasks": ["T1"], "acceptance_criteria": ["AC1"]}],
            }
        )
        mock_provider.generate.side_effect = [extract_resp, fit_resp, spike_resp]

        src = tmp_path / "paper.md"
        src.write_text("# Test Paper\nContent.")

        builder = PrototypeBuilder(mock_provider, mock_event_log)
        artifact = builder.analyze(
            str(src),
            slug="test-spike",
            scaffold=True,
            prototypes_dir=str(tmp_path / "prototypes"),
            spikes_dir=str(tmp_path / "spikes"),
        )

        scaffold = Path(artifact.scaffold_path)
        assert scaffold.exists()
        assert (scaffold / "README.md").exists()
        assert (scaffold / "plan.md").exists()
        assert (scaffold / "main.py").exists()
        assert (scaffold / "test_spike.py").exists()

    def test_scaffold_idempotent(self, mock_provider, mock_event_log, tmp_path):
        """Running scaffold twice doesn't overwrite existing files."""
        responses = [MagicMock() for _ in range(6)]
        for r in responses:
            r.text = json.dumps(
                {
                    "problem": "P",
                    "method": "M",
                    "assumptions": [],
                    "inputs": [],
                    "outputs": [],
                    "constraints": [],
                    "integration_points": [],
                    "risks": [],
                    "relevant_modules": [],
                    "timebox": "1 day",
                    "milestones": [
                        {"title": "M1", "tasks": ["T1"], "acceptance_criteria": ["AC1"]}
                    ],
                }
            )
        mock_provider.generate.side_effect = responses

        src = tmp_path / "paper.md"
        src.write_text("# Test\nContent.")

        builder = PrototypeBuilder(mock_provider, mock_event_log)
        spikes = str(tmp_path / "spikes")
        protos = str(tmp_path / "protos")

        # First run
        a1 = builder.analyze(
            str(src), slug="idem", scaffold=True, spikes_dir=spikes, prototypes_dir=protos
        )

        # Modify README to check idempotency
        (Path(a1.scaffold_path) / "README.md").write_text("CUSTOM")

        # Second run — reset side_effect
        mock_provider.generate.side_effect = responses[:3]
        a2 = builder.analyze(
            str(src), slug="idem", scaffold=True, spikes_dir=spikes, prototypes_dir=protos
        )
        readme2 = (Path(a2.scaffold_path) / "README.md").read_text()
        assert readme2 == "CUSTOM"  # Should NOT be overwritten


# ---------------------------------------------------------------------------
# CLI happy path
# ---------------------------------------------------------------------------


class TestCLI:
    def test_research_brief_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["research", "brief", "--help"])
        assert result.exit_code == 0
        assert "What Matters" in result.output or "brief" in result.output.lower()

    def test_research_prototype_help(self):
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["research", "prototype", "--help"])
        assert result.exit_code == 0
        assert "paper" in result.output.lower() or "prototype" in result.output.lower()

    def test_brief_no_sources_error(self):
        """Brief with no sources configured should error."""
        from typer.testing import CliRunner

        from brain.cli import app

        runner = CliRunner()
        # Pass an explicit option so typer routes to the brief subcommand
        result = runner.invoke(app, ["research", "brief", "--daily"])
        # Should fail (exit 1 for no sources, or exit 2 for usage error)
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# Model serialization
# ---------------------------------------------------------------------------


class TestModelSerialization:
    def test_prototype_artifact_to_dict(self):
        artifact = PrototypeArtifact(
            slug="test",
            source="https://example.com",
            title="Test Paper",
            extraction=PrototypeExtraction(
                problem="P",
                method="M",
                assumptions=["A"],
                inputs=["I"],
                outputs=["O"],
                constraints=["C"],
            ),
            stack_fit=StackFitAnalysis(
                integration_points=["IP"],
                risks=["R"],
                relevant_modules=["retrieve"],
            ),
            spike_plan=SpikePlan(
                slug="test",
                timebox="2d",
                milestones=[SpikeMilestone(title="M1", tasks=["T1"], acceptance_criteria=["AC"])],
            ),
        )
        d = artifact.to_dict()
        assert d["slug"] == "test"
        assert d["extraction"]["problem"] == "P"
        assert d["stack_fit"]["risks"] == ["R"]
        assert d["spike_plan"]["milestones"][0]["title"] == "M1"

    def test_source_item_fingerprint(self):
        a = SourceItem(title="T", content="C", url="https://x.com")
        b = SourceItem(title="T", content="C", url="https://x.com")
        assert a.fingerprint == b.fingerprint
        c = SourceItem(title="T2", content="C2", url="https://y.com")
        assert a.fingerprint != c.fingerprint
