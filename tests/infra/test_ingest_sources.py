"""Tests for the ingest source registry and refresh pipeline."""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from brain.db.migrator import run_migrations
from brain.ingest.models import CaptureStatus, RawCapture, SourceType
from brain.ingest.pipeline import PipelineResult
from brain.ingest.source_store import IngestSourceStore

pytestmark = [pytest.mark.integration]


@pytest.fixture
def db_path(tmp_path):
    """Create a temporary database with migrations applied."""
    path = tmp_path / "test.db"
    run_migrations(path)
    return path


@pytest.fixture
def store(db_path):
    return IngestSourceStore(db_path)


@pytest.fixture
def vault_dir(tmp_path):
    """Create a temporary vault directory with some markdown files."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note1.md").write_text("# Note 1\nSome content.")
    (vault / "note2.md").write_text("# Note 2\nMore content.")
    sub = vault / "sub"
    sub.mkdir()
    (sub / "deep.md").write_text("# Deep\nNested content.")
    return vault


# ─── IngestSourceStore unit tests ───────────────────────────────────────


class TestSourceStoreRegister:
    def test_register_new_source(self, store, vault_dir):
        src = store.register(vault_dir)
        assert src.root_path == str(vault_dir.resolve())
        assert src.enabled is True
        assert src.recursive is True
        assert src.refresh_interval_minutes == 30
        assert src.last_refreshed_at is None

    def test_register_with_label(self, store, vault_dir):
        src = store.register(vault_dir, label="My Vault")
        assert src.label == "My Vault"

    def test_register_custom_interval(self, store, vault_dir):
        src = store.register(vault_dir, refresh_interval_minutes=60)
        assert src.refresh_interval_minutes == 60

    def test_register_idempotent(self, store, vault_dir):
        store.register(vault_dir, label="first")
        src = store.register(vault_dir, label="second")
        assert src.label == "second"
        # Should still be one source
        assert len(store.list_sources()) == 1

    def test_register_non_recursive(self, store, vault_dir):
        src = store.register(vault_dir, recursive=False)
        assert src.recursive is False


class TestSourceStoreList:
    def test_list_empty(self, store):
        assert store.list_sources() == []

    def test_list_multiple(self, store, tmp_path):
        d1 = tmp_path / "a"
        d2 = tmp_path / "b"
        d1.mkdir()
        d2.mkdir()
        store.register(d1)
        store.register(d2)
        sources = store.list_sources()
        assert len(sources) == 2

    def test_list_enabled_only(self, store, tmp_path):
        d1 = tmp_path / "a"
        d2 = tmp_path / "b"
        d1.mkdir()
        d2.mkdir()
        store.register(d1)
        store.register(d2)
        store.set_enabled(d2, False)
        sources = store.list_sources(enabled_only=True)
        assert len(sources) == 1
        assert sources[0].root_path == str(d1.resolve())


class TestSourceStoreOperations:
    def test_get_source(self, store, vault_dir):
        store.register(vault_dir)
        src = store.get_source(vault_dir)
        assert src is not None
        assert src.root_path == str(vault_dir.resolve())

    def test_get_source_not_found(self, store, tmp_path):
        assert store.get_source(tmp_path / "nonexistent") is None

    def test_remove_source(self, store, vault_dir):
        store.register(vault_dir)
        assert store.remove(vault_dir) is True
        assert store.get_source(vault_dir) is None

    def test_remove_nonexistent(self, store, tmp_path):
        assert store.remove(tmp_path / "nonexistent") is False

    def test_set_enabled(self, store, vault_dir):
        store.register(vault_dir)
        store.set_enabled(vault_dir, False)
        src = store.get_source(vault_dir)
        assert src.enabled is False

    def test_set_enabled_re_enable(self, store, vault_dir):
        store.register(vault_dir)
        store.set_enabled(vault_dir, False)
        store.set_enabled(vault_dir, True)
        src = store.get_source(vault_dir)
        assert src.enabled is True

    def test_set_interval(self, store, vault_dir):
        store.register(vault_dir, refresh_interval_minutes=30)
        store.set_interval(vault_dir, 120)
        src = store.get_source(vault_dir)
        assert src.refresh_interval_minutes == 120

    def test_set_interval_nonexistent(self, store, tmp_path):
        assert store.set_interval(tmp_path / "nope", 60) is False


class TestSourceStoreRefresh:
    def test_record_refresh(self, store, vault_dir):
        store.register(vault_dir)
        store.record_refresh(vault_dir, files=3, chunks=12, skipped=0, errors=0)
        src = store.get_source(vault_dir)
        assert src.last_refreshed_at is not None
        assert src.last_refresh_files == 3
        assert src.last_refresh_chunks == 12
        assert src.last_refresh_skipped == 0
        assert src.last_refresh_errors == 0

    def test_record_refresh_updates_timestamp(self, store, vault_dir):
        store.register(vault_dir)
        store.record_refresh(vault_dir, files=1, chunks=4, skipped=0, errors=0)
        first = store.get_source(vault_dir).last_refreshed_at
        store.record_refresh(vault_dir, files=2, chunks=8, skipped=1, errors=0)
        second = store.get_source(vault_dir)
        assert second.last_refreshed_at >= first
        assert second.last_refresh_files == 2


class TestSourceStaleness:
    def test_never_refreshed_is_stale(self, store, vault_dir):
        store.register(vault_dir)
        src = store.get_source(vault_dir)
        assert src.is_stale is True

    def test_recently_refreshed_is_fresh(self, store, vault_dir):
        store.register(vault_dir, refresh_interval_minutes=30)
        store.record_refresh(vault_dir, files=1, chunks=2, skipped=0, errors=0)
        src = store.get_source(vault_dir)
        assert src.is_stale is False

    def test_old_refresh_is_stale(self, store, db_path, vault_dir):
        store.register(vault_dir, refresh_interval_minutes=1)
        # Manually set last_refreshed_at to 2 minutes ago
        old_time = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        with sqlite3.connect(str(store.db_path)) as conn:
            conn.execute(
                "UPDATE ingest_sources SET last_refreshed_at = ? WHERE root_path = ?",
                (old_time, str(vault_dir.resolve())),
            )
        src = store.get_source(vault_dir)
        assert src.is_stale is True

    def test_get_stale_sources(self, store, tmp_path):
        d1 = tmp_path / "fresh"
        d2 = tmp_path / "stale"
        d1.mkdir()
        d2.mkdir()
        store.register(d1, refresh_interval_minutes=60)
        store.register(d2, refresh_interval_minutes=60)
        store.record_refresh(d1, files=1, chunks=2, skipped=0, errors=0)
        # d2 is never refreshed → stale
        stale = store.get_stale_sources()
        assert len(stale) == 1
        assert stale[0].root_path == str(d2.resolve())

    def test_disabled_source_not_in_stale(self, store, tmp_path):
        d1 = tmp_path / "disabled_stale"
        d1.mkdir()
        store.register(d1)
        store.set_enabled(d1, False)
        stale = store.get_stale_sources()
        assert len(stale) == 0


# ─── CLI integration tests ─────────────────────────────────────────────


class TestIngestCLI:
    """Test the CLI commands via typer.testing."""

    @pytest.fixture
    def cli_runner(self):
        from typer.testing import CliRunner

        return CliRunner()

    @pytest.fixture
    def app(self):
        from brain.cli import app

        return app

    @pytest.fixture(autouse=True)
    def _isolate_store(self, store):
        """Ensure CLI uses our temp-db store, not the real one."""
        with patch("brain.cli.ingest.get_ingest_source_store", return_value=store):
            yield

    def test_ingest_sources_empty(self, cli_runner, app):
        result = cli_runner.invoke(app, ["ingest-sources"])
        assert result.exit_code == 0
        assert "No ingest sources" in result.output

    def test_ingest_sources_json_empty(self, cli_runner, app):
        result = cli_runner.invoke(app, ["ingest-sources", "--json"])
        assert result.exit_code == 0

    @patch("brain.cli.ingest._run_capture_ingest")
    def test_ingest_auto_registers(self, mock_ingest, cli_runner, app, vault_dir):
        mock_summary = MagicMock()
        mock_summary.indexed_count = 2
        mock_summary.total_chunks = 8
        mock_summary.skipped_unchanged = 0
        mock_summary.skipped_hidden = 0
        mock_summary.replaced_copies = 0
        mock_summary.kept_edited_copies = 0
        mock_summary.error_count = 0
        mock_summary.files = []
        mock_summary.routing_counts = {}
        mock_ingest.return_value = mock_summary

        result = cli_runner.invoke(app, ["ingest", str(vault_dir)])
        assert result.exit_code == 0
        assert "Source registered" in result.output

    @patch("brain.cli.ingest._run_capture_ingest")
    def test_ingest_no_register(self, mock_ingest, cli_runner, app, vault_dir):
        mock_summary = MagicMock()
        mock_summary.indexed_count = 1
        mock_summary.total_chunks = 4
        mock_summary.skipped_unchanged = 0
        mock_summary.skipped_hidden = 0
        mock_summary.replaced_copies = 0
        mock_summary.kept_edited_copies = 0
        mock_summary.error_count = 0
        mock_summary.files = []
        mock_summary.routing_counts = {}
        mock_ingest.return_value = mock_summary

        result = cli_runner.invoke(app, ["ingest", str(vault_dir), "--no-register"])
        assert result.exit_code == 0
        assert "Source registered" not in result.output

    @patch("brain.cli.ingest._run_capture_ingest")
    @patch("brain.cli.ingest._run_ingest")
    def test_ingest_legacy_index_uses_old_path(
        self,
        mock_legacy_ingest,
        mock_capture_ingest,
        cli_runner,
        app,
        vault_dir,
    ):
        mock_summary = MagicMock()
        mock_summary.indexed_count = 1
        mock_summary.total_chunks = 3
        mock_summary.skipped_unchanged = 0
        mock_summary.skipped_hidden = 0
        mock_summary.replaced_copies = 0
        mock_summary.kept_edited_copies = 0
        mock_summary.error_count = 0
        mock_summary.files = []
        mock_summary.routing_counts = {}
        mock_legacy_ingest.return_value = mock_summary

        result = cli_runner.invoke(app, ["ingest", str(vault_dir), "--legacy-index"])
        assert result.exit_code == 0
        assert mock_legacy_ingest.called
        assert not mock_capture_ingest.called
        assert "Legacy mode used" in result.output

    def test_ingest_normalize_routes_through_capture_pipeline(
        self, cli_runner, app, store, vault_dir, tmp_path
    ):
        out_vault = tmp_path / "normalized_vault"
        out_vault.mkdir()
        file_hash_store = MagicMock()
        file_hash_store.needs_update.return_value = (True, "hash-1")

        settings = MagicMock()
        settings.paths.vault = out_vault
        settings.ingest.supported_extensions = [".md"]
        settings.ingest.incremental = True
        settings.capture.entity_registry_path = None

        capture = RawCapture(
            source_type=SourceType.FILE,
            source_ref=str(vault_dir / "note1.md"),
            raw_text="# Note 1\nSome content.",
        )
        result_value = PipelineResult(
            capture_id=capture.capture_id,
            status=CaptureStatus.NORMALIZED,
            note_id="note_123",
            vault_path="00_inbox/note-1.md",
        )

        with (
            patch("brain.cli.ingest.get_settings", return_value=settings),
            patch("brain.cli.ingest.get_event_log", return_value=None),
            patch("brain.cli.ingest.get_vector_store", return_value=None),
            patch("brain.cli.ingest.get_file_hash_store", return_value=file_hash_store),
            patch("brain.cli._factory.get_capture_store", return_value=MagicMock()),
            patch("brain.ingest.adapters.file_import.capture_from_file", return_value=capture),
            patch(
                "brain.ingest.pipeline.process_capture", return_value=result_value
            ) as mock_process,
        ):
            result = cli_runner.invoke(app, ["ingest", str(vault_dir), "--normalize"])

        assert result.exit_code == 0
        assert mock_process.called
        file_hash_store.record_ingest.assert_called()
        sources = store.list_sources()
        assert len(sources) == 1
        assert sources[0].root_path == str(vault_dir.resolve())

    def test_ingest_normalize_defer_persists_capture(
        self, cli_runner, app, store, vault_dir, tmp_path
    ):
        out_vault = tmp_path / "normalized_vault"
        out_vault.mkdir()
        file_hash_store = MagicMock()
        file_hash_store.needs_update.return_value = (True, "hash-1")

        settings = MagicMock()
        settings.paths.vault = out_vault
        settings.ingest.supported_extensions = [".md"]
        settings.ingest.incremental = True
        settings.capture.entity_registry_path = None

        capture = RawCapture(
            source_type=SourceType.FILE,
            source_ref=str(vault_dir / "note1.md"),
            raw_text="# Note 1\nSome content.",
        )
        result_value = PipelineResult(
            capture_id=capture.capture_id,
            status=CaptureStatus.PERSISTED,
        )

        with (
            patch("brain.cli.ingest.get_settings", return_value=settings),
            patch("brain.cli.ingest.get_event_log", return_value=None),
            patch("brain.cli.ingest.get_vector_store", return_value=None),
            patch("brain.cli.ingest.get_file_hash_store", return_value=file_hash_store),
            patch("brain.cli._factory.get_capture_store", return_value=MagicMock()),
            patch("brain.ingest.adapters.file_import.capture_from_file", return_value=capture),
            patch(
                "brain.ingest.pipeline.persist_capture", return_value=result_value
            ) as mock_persist,
        ):
            result = cli_runner.invoke(app, ["ingest", str(vault_dir), "--normalize", "--defer"])

        assert result.exit_code == 0
        assert mock_persist.called
        file_hash_store.record_ingest.assert_called()

    def test_ingest_refresh_no_sources(self, cli_runner, app):
        result = cli_runner.invoke(app, ["ingest-refresh"])
        assert result.exit_code == 0
        assert "fresh" in result.output or "No enabled" in result.output

    def test_ingest_source_remove_not_found(self, cli_runner, app, tmp_path):
        result = cli_runner.invoke(app, ["ingest-source-remove", str(tmp_path / "nope")])
        assert "Not found" in result.output

    def test_ingest_source_disable_not_found(self, cli_runner, app, tmp_path):
        result = cli_runner.invoke(app, ["ingest-source-disable", str(tmp_path / "nope")])
        assert "Not found" in result.output

    def test_ingest_source_enable_not_found(self, cli_runner, app, tmp_path):
        result = cli_runner.invoke(app, ["ingest-source-enable", str(tmp_path / "nope")])
        assert "Not found" in result.output

    def test_ingest_source_interval_not_found(self, cli_runner, app, tmp_path):
        result = cli_runner.invoke(app, ["ingest-source-interval", str(tmp_path / "nope"), "60"])
        assert "Not found" in result.output

    def test_ingest_sources_shows_registered(self, cli_runner, app, store, vault_dir):
        store.register(vault_dir, label="test-vault")
        store.record_refresh(vault_dir, files=3, chunks=10, skipped=1, errors=0)
        result = cli_runner.invoke(app, ["ingest-sources"])
        assert result.exit_code == 0
        # Verify through store directly (Rich table rendering varies by terminal width)
        sources = store.list_sources()
        assert len(sources) == 1
        assert sources[0].label == "test-vault"
        assert sources[0].last_refresh_files == 3

    @patch("brain.cli.ingest._run_capture_ingest")
    def test_ingest_registers_absolute_path(self, mock_ingest, cli_runner, app, store, vault_dir):
        """sb ingest <relative> should register the resolved absolute path."""
        mock_summary = MagicMock()
        mock_summary.indexed_count = 1
        mock_summary.total_chunks = 4
        mock_summary.skipped_unchanged = 0
        mock_summary.skipped_hidden = 0
        mock_summary.replaced_copies = 0
        mock_summary.kept_edited_copies = 0
        mock_summary.error_count = 0
        mock_summary.files = []
        mock_summary.routing_counts = {}
        mock_ingest.return_value = mock_summary

        result = cli_runner.invoke(app, ["ingest", str(vault_dir)])
        assert result.exit_code == 0

        sources = store.list_sources()
        assert len(sources) == 1
        registered = sources[0].root_path
        # Must be absolute (resolved)
        assert Path(registered).is_absolute()
        assert registered == str(vault_dir.resolve())

    @patch("brain.cli.ingest._run_repo_capture_ingest")
    def test_ingest_repo_registers_source_remote(
        self, mock_ingest_repo, cli_runner, app, store, tmp_path
    ):
        """sb ingest-repo for a remote URL registers vault/08_git_docs_links/<name>/."""
        mock_summary = MagicMock()
        mock_summary.indexed_count = 5
        mock_summary.total_chunks = 20
        mock_summary.skipped_unchanged = 0
        mock_summary.skipped_hidden = 0
        mock_summary.replaced_copies = 0
        mock_summary.kept_edited_copies = 0
        mock_summary.error_count = 0
        mock_summary.files = []
        mock_summary.routing_counts = {"promote": 5}
        staged = (tmp_path / "vault" / "08_git_docs_links" / "mylib").resolve()
        mock_ingest_repo.return_value = (mock_summary, "sha123", staged)

        with patch("brain.cli.ingest.get_settings") as mock_settings:
            mock_settings.return_value.paths.vault = tmp_path / "vault"
            mock_settings.return_value.ingest.supported_extensions = [".md"]
            mock_settings.return_value.ingest.skip_hidden = True
            mock_settings.return_value.ingest.incremental = True
            mock_settings.return_value.chunking.max_chunk_size = 1100
            mock_settings.return_value.chunking.overlap = 180

            result = cli_runner.invoke(app, ["ingest-repo", "https://github.com/user/mylib.git"])

        assert result.exit_code == 0
        sources = store.list_sources()
        assert len(sources) == 1
        src = sources[0]
        assert src.label == "git:https://github.com/user/mylib.git"
        assert "08_git_docs_links/mylib" in src.root_path
        assert Path(src.root_path).is_absolute()

    @patch("brain.cli.ingest._run_repo_capture_ingest")
    def test_ingest_repo_registers_source_local(
        self, mock_ingest_repo, cli_runner, app, store, tmp_path
    ):
        """sb ingest-repo for a local repo registers the resolved repo path."""
        local_repo = tmp_path / "myrepo"
        local_repo.mkdir()
        (local_repo / ".git").mkdir()  # fake git repo

        mock_summary = MagicMock()
        mock_summary.indexed_count = 2
        mock_summary.total_chunks = 6
        mock_summary.skipped_unchanged = 0
        mock_summary.skipped_hidden = 0
        mock_summary.replaced_copies = 0
        mock_summary.kept_edited_copies = 0
        mock_summary.error_count = 0
        mock_summary.files = []
        mock_summary.routing_counts = {"distill": 2}
        mock_ingest_repo.return_value = (mock_summary, "sha123", local_repo.resolve())

        with patch("brain.cli.ingest.get_settings") as mock_settings:
            mock_settings.return_value.paths.vault = tmp_path / "vault"
            mock_settings.return_value.ingest.supported_extensions = [".md"]
            mock_settings.return_value.ingest.skip_hidden = True
            mock_settings.return_value.ingest.incremental = True
            mock_settings.return_value.chunking.max_chunk_size = 1100
            mock_settings.return_value.chunking.overlap = 180

            result = cli_runner.invoke(app, ["ingest-repo", str(local_repo)])

        assert result.exit_code == 0
        sources = store.list_sources()
        assert len(sources) == 1
        assert sources[0].root_path == str(local_repo.resolve())
        assert Path(sources[0].root_path).is_absolute()

    @patch("brain.cli.ingest._run_repo_capture_ingest")
    def test_ingest_repo_no_register(self, mock_ingest_repo, cli_runner, app, store, tmp_path):
        """sb ingest-repo --no-register skips source registration."""
        mock_summary = MagicMock()
        mock_summary.indexed_count = 1
        mock_summary.total_chunks = 3
        mock_summary.skipped_unchanged = 0
        mock_summary.skipped_hidden = 0
        mock_summary.replaced_copies = 0
        mock_summary.kept_edited_copies = 0
        mock_summary.error_count = 0
        mock_summary.files = []
        mock_summary.routing_counts = {}
        mock_ingest_repo.return_value = (
            mock_summary,
            "sha123",
            (tmp_path / "vault" / "08_git_docs_links" / "lib").resolve(),
        )

        with patch("brain.cli.ingest.get_settings") as mock_settings:
            mock_settings.return_value.paths.vault = tmp_path / "vault"
            mock_settings.return_value.ingest.supported_extensions = [".md"]
            mock_settings.return_value.ingest.skip_hidden = True
            mock_settings.return_value.ingest.incremental = True
            mock_settings.return_value.chunking.max_chunk_size = 1100
            mock_settings.return_value.chunking.overlap = 180

            result = cli_runner.invoke(
                app, ["ingest-repo", "https://github.com/user/lib.git", "--no-register"]
            )

        assert result.exit_code == 0
        assert len(store.list_sources()) == 0

    @patch("brain.cli.ingest._run_repo_capture_ingest")
    @patch("brain.cli.ingest.clone_and_ingest")
    def test_ingest_repo_legacy_index_uses_old_path(
        self,
        mock_clone,
        mock_capture_repo,
        cli_runner,
        app,
        store,
        tmp_path,
    ):
        mock_summary = MagicMock()
        mock_summary.indexed_count = 1
        mock_summary.total_chunks = 3
        mock_summary.skipped_unchanged = 0
        mock_summary.skipped_hidden = 0
        mock_summary.replaced_copies = 0
        mock_summary.kept_edited_copies = 0
        mock_summary.error_count = 0
        mock_summary.files = []
        mock_summary.routing_counts = {}
        mock_clone.return_value = mock_summary

        with patch("brain.cli.ingest.get_settings") as mock_settings:
            mock_settings.return_value.paths.vault = tmp_path / "vault"
            mock_settings.return_value.ingest.supported_extensions = [".md"]
            mock_settings.return_value.ingest.skip_hidden = True
            mock_settings.return_value.ingest.incremental = True
            mock_settings.return_value.chunking.max_chunk_size = 1100
            mock_settings.return_value.chunking.overlap = 180

            result = cli_runner.invoke(
                app,
                [
                    "ingest-repo",
                    "https://github.com/user/lib.git",
                    "--legacy-index",
                    "--no-register",
                ],
            )

        assert result.exit_code == 0
        assert mock_clone.called
        assert not mock_capture_repo.called
        assert "Legacy repo ingest used" in result.output

    @patch("brain.cli.ingest._run_capture_ingest")
    def test_ingest_refresh_runs_stale(self, mock_ingest, cli_runner, app, store, vault_dir):
        mock_summary = MagicMock()
        mock_summary.indexed_count = 1
        mock_summary.total_chunks = 3
        mock_summary.skipped_unchanged = 2
        mock_summary.error_count = 0
        mock_summary.routing_counts = {}
        mock_ingest.return_value = mock_summary

        # Register but don't record refresh → stale
        store.register(vault_dir)
        result = cli_runner.invoke(app, ["ingest-refresh"])
        assert result.exit_code == 0
        mock_ingest.assert_called_once()
        assert "1 indexed" in result.output
