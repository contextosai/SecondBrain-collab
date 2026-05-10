"""CLI coverage for source evidence recall commands."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.memory import MemoryStore, SourceEvidenceUnit
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


def test_memory_evidence_cli_search_show_stats_reindex(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = MemoryStore(settings.paths.db_path)
    stored = store.source_evidence_upsert(
        SourceEvidenceUnit(
            evidence_id="",
            source_type="capture",
            source_ref="capture:cli-test",
            anchor="vault/test.md#chunk-0",
            content="Quasar release notes mention the rollback anchor.",
            content_hash="",
            chunk_index=0,
            chunk_count=1,
        )
    )

    runner = CliRunner()
    search = runner.invoke(app, ["memory", "evidence", "search", "Quasar rollback", "--json"])
    assert search.exit_code == 0, search.output
    search_payload = json.loads(search.output)
    assert search_payload["count"] >= 1
    assert search_payload["results"][0]["evidence_id"] == stored.evidence_id

    show = runner.invoke(app, ["memory", "evidence", "show", stored.evidence_id, "--json"])
    assert show.exit_code == 0, show.output
    assert json.loads(show.output)["source_ref"] == "capture:cli-test"

    stats = runner.invoke(app, ["memory", "evidence", "stats", "--json"])
    assert stats.exit_code == 0, stats.output
    assert json.loads(stats.output)["source_evidence_total"] == 1

    reindex = runner.invoke(app, ["memory", "evidence", "reindex", "--limit", "10", "--json"])
    assert reindex.exit_code == 0, reindex.output
    assert json.loads(reindex.output)["fts_reindexed"] == 1
