"""Kernel-safe runtime service accessors shared across CLI and registry bootstrap."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from brain.config import Settings, get_settings
from brain.memory import (
    MemoryPolicy,
    MemoryRetriever,
    MemorySemanticIndex,
    MemoryStore,
    SourceEvidenceSemanticIndex,
)
from brain.obs import init_obs_validation
from brain.providers.embedding_factory import build_embedding_backend
from brain.retrieve import HybridRetriever
from brain.retrieve.profile import load_retrieval_profile
from brain.state import (
    EventLog,
    FileHashStore,
    VectorStore,
    assert_split_ready,
    run_migrations,
)

logger = logging.getLogger(__name__)
_OBS_VALIDATION_READY = False


def ensure_runtime_initialized() -> Settings:
    """Ensure the local runtime state is ready and return resolved settings."""
    settings = get_settings()
    try:
        settings.paths.state_dir.mkdir(parents=True, exist_ok=True)
        assert_split_ready(settings.paths.state_dir)
        run_migrations(settings.paths.db_path)
    except sqlite3.OperationalError as exc:
        raise RuntimeError(_state_database_error(settings, exc)) from None
    try:
        from brain.agent_builder.seed import seed_builtin_agents

        seed_builtin_agents(settings)
    except Exception:
        pass
    return settings


def _state_database_error(settings: Settings, exc: sqlite3.OperationalError) -> str:
    return (
        f"Unable to open SecondBrain state database at {settings.paths.db_path}: {exc}. "
        f"Ensure the state directory is writable ({settings.paths.state_dir}) or set "
        "SB_STATE_DIR to a writable path."
    )


def get_event_log() -> EventLog:
    """Return the shared event log with one-time observability validation."""
    global _OBS_VALIDATION_READY
    settings = ensure_runtime_initialized()
    event_log = EventLog(settings.paths.db_path)
    if not _OBS_VALIDATION_READY:
        try:
            init_obs_validation(
                event_log=event_log, contracts_dir=settings.control_plane.contracts_dir
            )
            _OBS_VALIDATION_READY = True
        except Exception:
            _OBS_VALIDATION_READY = False
    return event_log


def get_vector_store() -> VectorStore:
    """Return the default vector store for the active settings."""
    settings = ensure_runtime_initialized()
    return VectorStore(
        settings.paths.chroma_dir,
        model_name=settings.retrieval.embedding_model,
        fallback_model_names=settings.retrieval.embedding_fallback_models,
        embedding_backend=build_embedding_backend(
            model_name=settings.retrieval.embedding_model,
            fallback_model_names=list(settings.retrieval.embedding_fallback_models),
            hash_dim=384,
        ),
    )


def get_file_hash_store() -> FileHashStore:
    """Return the file-hash store for the active state DB."""
    settings = ensure_runtime_initialized()
    return FileHashStore(settings.paths.db_path)


def get_retriever() -> HybridRetriever:
    """Return the default hybrid retriever for the active repo root."""
    settings = get_settings()
    repo_root = settings.shell_exec.cwd_root
    profile = load_retrieval_profile(
        Path(repo_root) / "brain" / "retrieve" / "profile.yaml",
        default_top_k=settings.retrieval.top_k,
        default_vector_weight=settings.retrieval.vector_weight,
    )
    reranker = None
    if settings.retrieval.reranker_enabled:
        try:
            from brain.retrieve.reranker import build_reranker, configured_reranker

            kind, model = configured_reranker(settings.retrieval)
            reranker = build_reranker(kind, model, device=settings.retrieval.reranker_device)
        except Exception as exc:
            logger.warning("Reranker disabled (failed to load): %s", exc)
    return HybridRetriever(
        get_vector_store(),
        settings.paths.vault,
        default_top_k=profile.top_k,
        default_vector_weight=profile.vector_weight,
        reranker=reranker,
        enable_reranker_by_default=False,  # decided above, or "off" would not be off
        reranker_top_k_multiplier=settings.retrieval.reranker_top_k_multiplier,
        query_expansion_enabled=settings.retrieval.query_expansion_enabled,
        query_expansion_max_variants=settings.retrieval.query_expansion_max_variants,
        adaptive_top_k=settings.retrieval.adaptive_top_k,
    )


def _maybe_auto_migrate(settings) -> None:
    """Idempotently migrate legacy ``state/chroma`` into the configured backend."""
    from brain.memory.indexes import resolve_persist_root

    backend = (settings.retrieval.vector_backend or "lancedb").strip().lower()
    if backend == "chroma":
        return
    legacy = settings.paths.chroma_dir
    target = resolve_persist_root(settings)
    try:
        from brain.memory.indexes.migration import auto_migrate_chroma

        auto_migrate_chroma(legacy, target, target_backend=backend)
    except Exception as exc:  # pragma: no cover
        import logging as _logging

        _logging.getLogger(__name__).debug("auto-migrate skipped: %s", exc)


def get_memory_store() -> MemoryStore | None:
    """Return the memory store when memory is enabled, otherwise ``None``."""
    settings = ensure_runtime_initialized()
    if not settings.memory.enabled:
        return None
    from brain.memory.indexes import resolve_persist_root

    embedding_backend = build_embedding_backend(
        model_name=settings.retrieval.embedding_model,
        fallback_model_names=list(settings.retrieval.embedding_fallback_models),
        hash_dim=256,
    )
    _maybe_auto_migrate(settings)
    backend_name = (settings.retrieval.vector_backend or "lancedb").strip().lower()
    persist_root = resolve_persist_root(settings)
    semantic_index = MemorySemanticIndex(
        persist_root / "memory",
        embedding_backend=embedding_backend,
        backend=backend_name,
    )
    source_evidence_index = SourceEvidenceSemanticIndex(
        persist_root / "source_evidence",
        embedding_backend=embedding_backend,
        backend=backend_name,
    )
    return MemoryStore(
        settings.paths.db_path,
        event_log=get_event_log(),
        semantic_index=semantic_index,
        source_evidence_index=source_evidence_index,
    )


def get_memory_retriever() -> MemoryRetriever | None:
    """Return the configured memory retriever when memory is enabled."""
    settings = ensure_runtime_initialized()
    if not settings.memory.enabled:
        return None
    store = get_memory_store()
    if store is None:
        return None
    semantic_index = (
        store.semantic_index if isinstance(store.semantic_index, MemorySemanticIndex) else None
    )
    return MemoryRetriever(
        store,
        policy=MemoryPolicy(settings.memory),
        semantic_index=semantic_index,
        token_budget=settings.memory.token_budget,
        topk_semantic=settings.memory.retrieval.topk_semantic,
        topk_fts=settings.memory.retrieval.topk_fts,
    )
