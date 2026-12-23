"""Shared readiness checks for onboarding, home, and doctor flows."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from brain.config import get_config_path, get_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.providers.provider_registry import get_provider_spec
from brain.providers.setup_hints import (
    SYNTH_PROVIDER_ENV,
    provider_requirement_status,
    provider_setup_hint,
)

DEFAULT_VAULT_SUBDIRS = ("00_inbox", "03_decisions", "04_meetings")
_PROVIDER_KEYS = (
    ("OPENAI_API_KEY", "openai"),
    ("ANTHROPIC_API_KEY", "anthropic"),
    ("GOOGLE_API_KEY", "gemini"),
    ("DASHSCOPE_API_KEY", "qwen"),
)


@dataclass(frozen=True)
class CliReadiness:
    config_path: Path
    config_present: bool
    vault_path: Path
    vault_exists: bool
    vault_doc_count: int
    provider_names: tuple[str, ...]
    promoted_knowledge_ready: bool
    promoted_knowledge_count: int
    context_index_ready: bool
    context_item_count: int
    recent_session_count: int
    recent_session_ids: tuple[str, ...]
    db_path: Path

    @property
    def first_run(self) -> bool:
        return (
            not self.config_present
            and self.vault_doc_count == 0
            and not self.provider_names
            and self.recent_session_count == 0
        )


def _count_vault_docs(vault_path: Path) -> int:
    if not vault_path.exists():
        return 0
    try:
        return sum(
            1 for path in vault_path.rglob("*") if path.is_file() and not path.name.startswith(".")
        )
    except OSError:
        return 0


def _provider_names() -> tuple[str, ...]:
    return tuple(name for env_var, name in _PROVIDER_KEYS if os.environ.get(env_var))


def selectable_synthesis_provider_names() -> tuple[str, ...]:
    return tuple(name for _, name in _PROVIDER_KEYS)


def selectable_synthesis_provider_statuses() -> tuple[tuple[str, bool], ...]:
    return tuple((name, bool(os.environ.get(env_var))) for env_var, name in _PROVIDER_KEYS)


def context_index_status(db_path: Path) -> tuple[bool, int]:
    knowledge_db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    if not knowledge_db_path.exists():
        return False, 0
    try:
        with sqlite3.connect(knowledge_db_path) as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='context_items'"
            ).fetchone()
            if row is None:
                return False, 0
            count = int(conn.execute("SELECT COUNT(*) FROM context_items").fetchone()[0])
            return count > 0, count
    except sqlite3.Error:
        return False, 0


def context_index_layers(db_path: Path) -> tuple[tuple[str, int], ...]:
    knowledge_db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    if not knowledge_db_path.exists():
        return ()
    try:
        with sqlite3.connect(knowledge_db_path) as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='context_items'"
            ).fetchone()
            if row is None:
                return ()
            rows = conn.execute(
                "SELECT layer, COUNT(*) FROM context_items GROUP BY layer ORDER BY layer"
            ).fetchall()
        return tuple((str(layer), int(count)) for layer, count in rows)
    except sqlite3.Error:
        return ()


def promoted_knowledge_status(db_path: Path) -> tuple[bool, int]:
    knowledge_db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    if not knowledge_db_path.exists():
        return False, 0
    try:
        with sqlite3.connect(knowledge_db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            total = 0
            if "facts" in tables:
                total += int(conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0])
            if "workflow_assets" in tables:
                total += int(conn.execute("SELECT COUNT(*) FROM workflow_assets").fetchone()[0])
            if "open_loop_items" in tables:
                total += int(
                    conn.execute(
                        "SELECT COUNT(*) FROM open_loop_items WHERE status = 'open'"
                    ).fetchone()[0]
                )
            if "decision_catalog" in tables:
                total += int(conn.execute("SELECT COUNT(*) FROM decision_catalog").fetchone()[0])
            return total > 0, total
    except sqlite3.Error:
        return False, 0


def runtime_context_status(db_path: Path) -> tuple[bool, int]:
    promoted_ready, promoted_count = promoted_knowledge_status(db_path)
    context_ready, context_count = context_index_status(db_path)
    total = promoted_count + context_count
    return promoted_ready or context_ready, total


def _usable_without_api_key(provider_name: str) -> bool:
    """Whether *provider_name* can synthesize with no API key in the environment.

    Local runtimes (Ollama) and providers that authenticate through ambient
    cloud credentials (Bedrock, Vertex) declare no ``api_key_env`` *and* mark
    credentials optional. Gating them on an environment variable that cannot
    exist makes them permanently unavailable -- the defect behind a local-only
    install never reaching its model.

    Both conditions are required. ``local`` also has no ``api_key_env``, but it
    does not mark credentials optional: it is the offline echo placeholder, not
    a synthesis backend, and must stay unavailable so callers fall back to
    citation-only output.
    """
    spec = get_provider_spec(provider_name)
    if spec is None:
        return False
    return spec.api_key_env is None and bool(getattr(spec, "api_key_optional", False))


def _synthesis_provider_candidates(settings) -> list[str]:
    """Providers in the order the runtime will actually try them.

    Mirrors ``DataAgent._get_provider``: an explicit override wins, then
    ``chat.default_provider``, then the ``resilience.providers`` failover list.
    Readiness that consults a different order than the runtime answers a
    different question than the caller is asking -- which is how a configured
    local model ended up reported as unavailable while the runtime would have
    used it.
    """
    candidates: list[str] = []
    chat_cfg = getattr(settings, "chat", None)
    chat_default = getattr(chat_cfg, "default_provider", None) if chat_cfg else None
    if chat_default:
        candidates.append(str(chat_default).strip().lower())
    for raw_name in getattr(settings.resilience, "providers", None) or []:
        provider_name = str(raw_name or "").strip().lower()
        if provider_name and provider_name not in candidates:
            candidates.append(provider_name)
    return candidates


def default_synthesis_provider_available(settings=None) -> bool:
    """Whether any configured provider can be used for synthesis.

    Scans every candidate, unlike :func:`default_synthesis_provider_status`,
    which reports only the primary one for display.
    """
    if settings is None:
        settings = get_settings()
    for provider_name in _synthesis_provider_candidates(settings):
        if _usable_without_api_key(provider_name):
            return True
        env_var = SYNTH_PROVIDER_ENV.get(provider_name)
        if env_var and os.environ.get(env_var):
            return True
    return False


def default_synthesis_provider_status(settings=None) -> tuple[str | None, bool, str]:
    """Report the provider the runtime will actually reach for, and its state."""
    if settings is None:
        settings = get_settings()
    for provider_name in _synthesis_provider_candidates(settings):
        env_var = SYNTH_PROVIDER_ENV.get(provider_name)
        if env_var is None:
            return provider_name, True, provider_name
        if os.environ.get(env_var):
            return provider_name, True, f"{provider_name} via {env_var}"
        return provider_name, False, f"{provider_name} selected but {env_var} is not set"
    return None, False, "No synthesis provider selected"


def default_synthesis_provider_summary(settings=None) -> tuple[str | None, str, str]:
    provider_name, provider_ready, provider_detail = default_synthesis_provider_status(settings)
    if provider_ready:
        return provider_name, "configured", provider_detail
    if provider_name:
        return provider_name, "not_ready", provider_detail
    return None, "not_configured", provider_detail


def synthesis_provider_requirement_status(provider_name: str) -> tuple[bool, str]:
    return provider_requirement_status(provider_name)


def synthesis_provider_setup_hint(provider_name: str) -> str | None:
    return provider_setup_hint(provider_name)


def _recent_sessions(db_path: Path, *, limit: int = 3) -> tuple[int, tuple[str, ...]]:
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    if not runtime_db_path.exists():
        return 0, ()
    try:
        with sqlite3.connect(runtime_db_path) as conn:
            rows = conn.execute(
                """
                SELECT session_id
                FROM chat_sessions
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            total = int(conn.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0])
            return total, tuple(str(row[0]) for row in rows if row and row[0])
    except sqlite3.Error:
        return 0, ()


def collect_cli_readiness() -> CliReadiness:
    settings = get_settings()
    config_path = get_config_path()
    vault_path = settings.paths.vault
    db_path = settings.paths.runtime_db_path
    promoted_ready, promoted_count = promoted_knowledge_status(db_path)
    context_ready, context_count = context_index_status(db_path)
    session_count, recent_session_ids = _recent_sessions(db_path)
    return CliReadiness(
        config_path=config_path,
        config_present=config_path.exists(),
        vault_path=vault_path,
        vault_exists=vault_path.exists(),
        vault_doc_count=_count_vault_docs(vault_path),
        provider_names=_provider_names(),
        promoted_knowledge_ready=promoted_ready,
        promoted_knowledge_count=promoted_count,
        context_index_ready=context_ready,
        context_item_count=context_count,
        recent_session_count=session_count,
        recent_session_ids=recent_session_ids,
        db_path=db_path,
    )


def ensure_vault_scaffold(vault_path: Path) -> list[Path]:
    created: list[Path] = []
    if not vault_path.exists():
        vault_path.mkdir(parents=True, exist_ok=True)
        created.append(vault_path)
    for name in DEFAULT_VAULT_SUBDIRS:
        path = vault_path / name
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
            created.append(path)
    return created
