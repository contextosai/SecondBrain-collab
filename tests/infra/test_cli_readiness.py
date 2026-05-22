from __future__ import annotations

from types import SimpleNamespace

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, db_path_for
from brain.runtime.readiness import (
    context_index_layers,
    context_index_status,
    default_synthesis_provider_available,
    default_synthesis_provider_status,
    promoted_knowledge_status,
    runtime_context_status,
    synthesis_provider_requirement_status,
    synthesis_provider_setup_hint,
)


def test_runtime_context_status_counts_promoted_knowledge_without_offline_index(tmp_path) -> None:
    state_anchor = tmp_path / "events.db"
    run_migrations(state_anchor)
    knowledge_db_path = db_path_for(StateDatabase.KNOWLEDGE, state_anchor)

    import sqlite3

    with sqlite3.connect(knowledge_db_path) as conn:
        conn.execute(
            """
            INSERT INTO facts (
                fact_id, namespace, subject, predicate, object_text, canonical_text,
                confidence, validity_start, validity_end, last_verified_at,
                superseded_by, source_priority, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "fact_test",
                "default",
                "SecondBrain",
                "uses",
                "SQLite",
                "SecondBrain uses SQLite for local state.",
                0.9,
                None,
                None,
                None,
                None,
                1.0,
                "{}",
            ),
        )

    promoted_ready, promoted_count = promoted_knowledge_status(state_anchor)
    offline_ready, offline_count = context_index_status(state_anchor)
    runtime_ready, runtime_count = runtime_context_status(state_anchor)

    assert promoted_ready is True
    assert promoted_count == 1
    assert offline_ready is False
    assert offline_count == 0
    assert runtime_ready is True
    assert runtime_count == 1


def test_default_synthesis_provider_available_requires_env_backed_provider(monkeypatch) -> None:
    settings = SimpleNamespace(
        resilience=SimpleNamespace(providers=["anthropic", "openai", "local"])
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)

    assert default_synthesis_provider_available(settings) is False

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    assert default_synthesis_provider_available(settings) is True


def test_default_synthesis_provider_status_reports_missing_and_configured_provider(
    monkeypatch,
) -> None:
    settings = SimpleNamespace(resilience=SimpleNamespace(providers=["anthropic", "openai"]))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    provider_name, ready, detail = default_synthesis_provider_status(settings)
    assert provider_name == "anthropic"
    assert ready is False
    assert "ANTHROPIC_API_KEY" in detail

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    provider_name, ready, detail = default_synthesis_provider_status(settings)
    assert provider_name == "anthropic"
    assert ready is True
    assert "anthropic via ANTHROPIC_API_KEY" == detail


def test_synthesis_provider_requirement_status_and_hint(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    ready, detail = synthesis_provider_requirement_status("gemini")
    assert ready is False
    assert detail == "gemini selected but GOOGLE_API_KEY is not set"
    assert synthesis_provider_setup_hint("gemini") == "scripts/sb-secrets set GOOGLE_API_KEY ..."

    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    ready, detail = synthesis_provider_requirement_status("gemini")
    assert ready is True
    assert detail == "gemini via GOOGLE_API_KEY"


def test_synthesis_provider_requirement_status_accepts_qwen(monkeypatch) -> None:
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)

    ready, detail = synthesis_provider_requirement_status("qwen")
    assert ready is False
    assert detail == "qwen selected but DASHSCOPE_API_KEY is not set"
    assert synthesis_provider_setup_hint("qwen") == "scripts/sb-secrets set DASHSCOPE_API_KEY ..."

    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    ready, detail = synthesis_provider_requirement_status("qwen")
    assert ready is True
    assert detail == "qwen via DASHSCOPE_API_KEY"


def test_context_index_layers_returns_sorted_counts(tmp_path) -> None:
    state_anchor = tmp_path / "events.db"
    run_migrations(state_anchor)
    knowledge_db_path = db_path_for(StateDatabase.KNOWLEDGE, state_anchor)

    import sqlite3

    with sqlite3.connect(knowledge_db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO context_items (
                id, layer, type, title, body, metadata_json, source_uri, hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            ("a", "MEMORY", "doc", "A", "body", "{}", None, "ha", "", ""),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO context_items (
                id, layer, type, title, body, metadata_json, source_uri, hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            ("b", "ANNOTATION", "doc", "B", "body", "{}", None, "hb", "", ""),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO context_items (
                id, layer, type, title, body, metadata_json, source_uri, hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            ("c", "MEMORY", "doc", "C", "body", "{}", None, "hc", "", ""),
        )

    assert context_index_layers(state_anchor) == (("ANNOTATION", 1), ("MEMORY", 2))
