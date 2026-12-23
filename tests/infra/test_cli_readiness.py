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


def test_keyless_local_provider_counts_as_available(monkeypatch) -> None:
    """Ollama has no API key env var, so an env check can never pass for it.

    Gating synthesis on a credential the provider does not define left a working
    local install permanently reported as unavailable, and `sb ask` fell back to
    citation-only output without ever contacting the model.
    """
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    settings = SimpleNamespace(resilience=SimpleNamespace(providers=["ollama"]))

    assert default_synthesis_provider_available(settings) is True


def test_echo_placeholder_does_not_count_as_available(monkeypatch) -> None:
    """`local` also declares no API key, but it is not a synthesis backend.

    It is the offline echo placeholder. Unlike Ollama it does not mark
    credentials optional, which is how the two are told apart.
    """
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    settings = SimpleNamespace(resilience=SimpleNamespace(providers=["local"]))

    assert default_synthesis_provider_available(settings) is False


def test_unknown_provider_does_not_count_as_available(monkeypatch) -> None:
    """A typo in the provider list must not be read as a keyless provider."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    settings = SimpleNamespace(resilience=SimpleNamespace(providers=["notaprovider"]))

    assert default_synthesis_provider_available(settings) is False


def test_readiness_follows_the_chat_default_provider(monkeypatch) -> None:
    """Readiness must judge the provider the runtime will actually use.

    ``DataAgent._get_provider`` prefers ``chat.default_provider`` over the
    ``resilience.providers`` failover list. Readiness that consulted only the
    failover list answered a different question than the caller asked.
    """
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    settings = SimpleNamespace(
        chat=SimpleNamespace(default_provider="ollama"),
        resilience=SimpleNamespace(providers=["openai"]),
    )

    assert default_synthesis_provider_available(settings) is True

    provider_name, ready, _detail = default_synthesis_provider_status(settings)
    assert provider_name == "ollama"
    assert ready is True


def test_chat_default_provider_without_key_is_not_ready(monkeypatch) -> None:
    """The chat default winning must not paper over a missing credential."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    settings = SimpleNamespace(
        chat=SimpleNamespace(default_provider="gemini"),
        resilience=SimpleNamespace(providers=["gemini"]),
    )

    assert default_synthesis_provider_available(settings) is False

    provider_name, ready, detail = default_synthesis_provider_status(settings)
    assert provider_name == "gemini"
    assert ready is False
    assert "GOOGLE_API_KEY" in detail
