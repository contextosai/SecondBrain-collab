"""CLI tests for context indexing commands."""

from __future__ import annotations

import json
import sqlite3

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_context_index_and_alias(monkeypatch, test_env) -> None:
    _ = test_env

    monkeypatch.setattr(
        "brain.cli.context.ContextCompiler.compile",
        lambda self: {"status": "ok", "count": 7, "layers": {"USAGE": 2, "ANNOTATION": 5}},
    )

    direct = runner.invoke(app, ["context", "index", "--json"])
    assert direct.exit_code == 0
    direct_payload = json.loads(direct.stdout)
    assert direct_payload["count"] == 7

    alias = runner.invoke(app, ["index", "--json"])
    assert alias.exit_code == 0
    alias_payload = json.loads(alias.stdout)
    assert alias_payload == direct_payload


def test_context_sources_groups_by_source_and_filters_layer(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    knowledge_db_path = db_path_for(StateDatabase.KNOWLEDGE, settings.paths.db_path)

    with sqlite3.connect(knowledge_db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO context_items (
                id, layer, type, title, body, metadata_json, source_uri, hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            (
                "code_module",
                "CODE_ENRICHMENT",
                "code_enrichment",
                "brain/cli/context.py",
                "body",
                json.dumps({"path": "brain/cli/context.py"}),
                "brain/cli/context.py",
                "h1",
                "",
                "",
            ),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO context_items (
                id, layer, type, title, body, metadata_json, source_uri, hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            (
                "code_symbol",
                "CODE_ENRICHMENT",
                "code_symbol",
                "brain/cli/context.py:context_sources",
                "body",
                json.dumps({"path": "brain/cli/context.py"}),
                "brain/cli/context.py",
                "h2",
                "",
                "",
            ),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO context_items (
                id, layer, type, title, body, metadata_json, source_uri, hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            (
                "decision_one",
                "DECISION",
                "decision_catalog",
                "Keep repo local-first",
                "body",
                json.dumps({"source_path": "vault/03_decisions/repo.md"}),
                "vault/03_decisions/repo.md",
                "h3",
                "",
                "",
            ),
        )

    grouped = runner.invoke(app, ["context", "sources", "--layer", "code_enrichment", "--json"])
    assert grouped.exit_code == 0
    grouped_payload = json.loads(grouped.stdout)
    assert grouped_payload["grouped"] is True
    assert grouped_payload["layer"] == "CODE_ENRICHMENT"
    assert grouped_payload["count"] == 1
    assert grouped_payload["sources"][0]["source"] == "brain/cli/context.py"
    assert grouped_payload["sources"][0]["item_count"] == 2

    items = runner.invoke(
        app,
        ["context", "sources", "--layer", "DECISION", "--items", "--json"],
    )
    assert items.exit_code == 0
    items_payload = json.loads(items.stdout)
    assert items_payload["grouped"] is False
    assert items_payload["count"] == 1
    assert items_payload["items"][0]["source"] == "vault/03_decisions/repo.md"
