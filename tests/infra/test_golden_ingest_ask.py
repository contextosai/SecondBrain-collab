"""Golden test for ingest + ask workflow."""

from dataclasses import dataclass

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.state import EventLog, FileHashStore, VectorStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


@dataclass
class _FakeDataAgentResult:
    question: str
    answer: str
    intent: str
    context_items_used: int
    sql_executed: bool
    workflow_run: bool
    workflow_id: str | None
    run_id: str
    sources: list[str]
    data_rows: int = 0
    plan: list[str] | None = None


class _FakeDataAgent:
    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs

    def answer(self, question: str) -> _FakeDataAgentResult:
        return _FakeDataAgentResult(
            question=question,
            answer="Synthesized from promoted knowledge.",
            intent="synthesis",
            context_items_used=2,
            sql_executed=False,
            workflow_run=False,
            workflow_id=None,
            run_id="run_test",
            sources=["fact://sqlite-choice", "decision://sqlite-choice"],
            plan=["retrieve", "synthesize"],
        )


class TestGoldenIngestAsk:
    """Golden path test for the ingest -> ask workflow."""

    def test_ingest_creates_chunks(self, test_env):
        """Test that ingest processes fixture files and creates chunks."""
        vault = test_env["vault"]

        # Run ingest
        result = runner.invoke(app, ["ingest", str(vault)])

        assert result.exit_code == 0
        assert "2 files indexed" in result.stdout
        assert "chunks" in result.stdout
        assert "Routing:" in result.stdout

        # Verify vector store has chunks
        settings = get_settings()
        vs = VectorStore(settings.paths.chroma_dir)
        count = vs.count()
        assert count > 0, "Vector store should have chunks after ingest"

        # Verify file hashes are recorded
        fhs = FileHashStore(settings.paths.db_path)
        stats = fhs.get_stats()
        assert stats["file_count"] == 4, "Each note and the copy ingest filed of it"

    def test_incremental_ingest_skips_unchanged(self, test_env):
        """Test that incremental ingest skips unchanged files."""
        vault = test_env["vault"]

        # First ingest
        result1 = runner.invoke(app, ["ingest", str(vault)])
        assert result1.exit_code == 0

        # Second ingest should skip files
        result2 = runner.invoke(app, ["ingest", str(vault)])
        assert result2.exit_code == 0
        assert "Skipped" in result2.stdout or "0 files indexed" in result2.stdout

    def test_force_reingest(self, test_env):
        """Test that --force flag re-ingests all files."""
        vault = test_env["vault"]

        # First ingest
        runner.invoke(app, ["ingest", str(vault)])

        # Force re-ingest
        result = runner.invoke(app, ["ingest", str(vault), "--force"])
        assert result.exit_code == 0
        assert "indexed" in result.stdout

    def test_ask_returns_relevant_content(self, test_env):
        """Test that ask command returns relevant content from vault."""
        vault = test_env["vault"]

        # First ingest
        result = runner.invoke(app, ["ingest", str(vault)])
        assert result.exit_code == 0

        # Ask a question about SQLite (mentioned in fixture)
        result = runner.invoke(app, ["ask", "Why was SQLite chosen?", "--provider", "local"])

        assert result.exit_code == 0
        # Should find the decision about SQLite
        assert "SQLite" in result.stdout or "sqlite" in result.stdout.lower()

    def test_ask_with_citations(self, test_env):
        """Test that ask command includes source citations."""
        vault = test_env["vault"]

        # Ingest
        runner.invoke(app, ["ingest", str(vault)])

        # Ask about vector embeddings
        result = runner.invoke(app, ["ask", "What are vector embeddings?"])

        assert result.exit_code == 0
        # Should include source citation
        assert ".md" in result.stdout  # File reference in citations

    def test_ask_offline_fallback_extracts_deadline_dates(self, test_env):
        """Ask should still answer from the vault before context index exists."""
        vault = test_env["vault"]
        transcript = vault / "meeting_transcript.md"
        transcript.write_text(
            "\n".join(
                [
                    "# Weekly Product & Ops Sync",
                    "Date: 2026-02-14",
                    "- **DECISION [2026-02-14]**: Rollout uses a 10% canary.",
                    "  owner: Rahul",
                    "  due: 2026-03-15",
                    "- **DECISION [2026-02-14]**: Travel policy stays 4-star max.",
                    "  owner: Ava",
                    "  due: 2026-03-20",
                ]
            ),
            encoding="utf-8",
        )

        runner.invoke(app, ["ingest", str(vault)])

        result = runner.invoke(
            app, ["ask", "List explicit deadline dates from the meeting transcript."]
        )

        assert result.exit_code == 0
        assert "2026-03-15" in result.stdout
        assert "2026-03-20" in result.stdout

    def test_ask_prefers_data_agent_when_promoted_knowledge_exists_without_offline_index(
        self, test_env, monkeypatch
    ):
        vault = test_env["vault"]
        monkeypatch.setattr("brain.data_agent.DataAgent", _FakeDataAgent)

        ingest_result = runner.invoke(app, ["ingest", str(vault)])
        assert ingest_result.exit_code == 0

        result = runner.invoke(app, ["ask", "Why was SQLite chosen?"])

        assert result.exit_code == 0
        assert "Synthesized from promoted knowledge." in result.stdout
        assert "intent:synthesis" in result.stdout

    def test_pack_generates_context(self, test_env):
        """Test that pack command generates valid context pack."""
        vault = test_env["vault"]

        # Ingest
        runner.invoke(app, ["ingest", str(vault)])

        # Generate pack
        result = runner.invoke(app, ["pack", "Help me understand the project"])

        assert result.exit_code == 0
        assert "intent" in result.stdout
        assert "relevant_facts" in result.stdout
        assert "durable_facts" in result.stdout

    def test_export_pack_json(self, test_env):
        """Test export-pack with JSON format."""
        vault = test_env["vault"]

        runner.invoke(app, ["ingest", str(vault)])

        result = runner.invoke(app, ["export-pack", "project overview", "--format", "json"])

        assert result.exit_code == 0
        assert "intent" in result.stdout
        assert "relevant_facts" in result.stdout

    def test_export_pack_markdown(self, test_env):
        """Test export-pack with Markdown format."""
        vault = test_env["vault"]

        runner.invoke(app, ["ingest", str(vault)])

        result = runner.invoke(app, ["export-pack", "project overview", "--format", "md"])

        assert result.exit_code == 0
        assert "# Context Pack:" in result.stdout
        assert "## Relevant Facts" in result.stdout

    def test_open_loops_finds_todos(self, test_env):
        """Test that open-loops command finds TODOs and OPENLOOPs."""
        vault = test_env["vault"]

        result = runner.invoke(app, ["open-loops", "--vault", str(vault)])

        assert result.exit_code == 0
        assert "TODO" in result.stdout
        assert "Add support for more file formats" in result.stdout
        assert "OPENLOOP" in result.stdout or "Open Loops" in result.stdout

    def test_decision_extract(self, test_env):
        """Test that decision-extract extracts decisions from markdown."""
        vault = test_env["vault"]
        sample_file = vault / "sample_project.md"

        result = runner.invoke(
            app,
            ["decision-extract", str(sample_file), "--vault", str(vault)],
        )

        assert result.exit_code == 0
        assert "2 decisions" in result.stdout
        assert "Decisions written to" in result.stdout

        # Check decision file was created
        decisions_dir = vault / "03_decisions"
        assert decisions_dir.exists()
        decision_files = list(decisions_dir.glob("extracted_*.md"))
        assert len(decision_files) > 0

    def test_doctor_runs_successfully(self, test_env):
        """Test that doctor command runs and reports status."""
        result = runner.invoke(app, ["doctor"])

        assert result.exit_code == 0
        assert "SecondBrain Doctor" in result.stdout
        assert "Python version" in result.stdout
        assert "Promoted knowledge" in result.stdout


class TestEventLogging:
    """Test that events are properly logged."""

    def test_ingest_logged(self, test_env):
        """Test that ingest events are logged."""
        vault = test_env["vault"]

        runner.invoke(app, ["ingest", str(vault)])

        settings = get_settings()
        event_log = EventLog(settings.paths.db_path)
        recent = event_log.get_recent_ingests(limit=10)

        assert len(recent) >= 2  # At least our 2 fixture files
        paths = [r["path"] for r in recent]
        assert any("sample_project.md" in p for p in paths)

    def test_ask_logged(self, test_env):
        """Test that ask events are logged."""
        vault = test_env["vault"]

        runner.invoke(app, ["ingest", str(vault)])
        runner.invoke(app, ["ask", "What is SecondBrain?"])

        settings = get_settings()
        event_log = EventLog(settings.paths.db_path)
        recent = event_log.get_recent_answers(limit=5)

        assert len(recent) >= 1
        assert "SecondBrain" in recent[0]["question"]
