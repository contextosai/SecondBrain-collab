"""Path resolution utilities for the SDK.

Resolution order: explicit kwarg > SB_* env vars > config file defaults.
"""

from __future__ import annotations

import os
from pathlib import Path


def resolve_vault_path(vault_path: str | Path | None = None) -> Path:
    """Return the resolved vault directory path.

    Args:
        vault_path: Explicit override (kwarg or string).

    Returns:
        Resolved Path — caller should check existence.
    """
    if vault_path is not None:
        return Path(vault_path).expanduser().resolve()
    if env := os.environ.get("SB_VAULT_DIR"):
        return Path(env).expanduser().resolve()
    # Delegate to brain.config for full resolution (config-file support).
    try:
        from brain.config import get_vault_dir

        return get_vault_dir().resolve()
    except Exception:
        return (Path.cwd() / "vault").resolve()


def resolve_state_dir(state_dir: str | Path | None = None) -> Path:
    """Return the resolved state directory path."""
    if state_dir is not None:
        return Path(state_dir).expanduser().resolve()
    if env := os.environ.get("SB_STATE_DIR"):
        return Path(env).expanduser().resolve()
    try:
        from brain.config import get_state_dir

        return get_state_dir().resolve()
    except Exception:
        return (Path.home() / ".secondbrain" / "state").resolve()


def resolve_db_path(db_path: str | Path | None = None, *, state_dir: Path | None = None) -> Path:
    """Return the resolved runtime SQLite DB path (runtime.db inside state_dir)."""
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    sdir = state_dir or resolve_state_dir()
    return sdir / "runtime.db"


def resolve_runtime_db_path(
    db_path: str | Path | None = None, *, state_dir: Path | None = None
) -> Path:
    """Return the resolved runtime SQLite DB path."""
    return resolve_db_path(db_path, state_dir=state_dir)


def resolve_memory_db_path(
    db_path: str | Path | None = None, *, state_dir: Path | None = None
) -> Path:
    """Return the resolved memory SQLite DB path."""
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    sdir = state_dir or resolve_state_dir()
    return sdir / "memory.db"


def resolve_knowledge_db_path(
    db_path: str | Path | None = None, *, state_dir: Path | None = None
) -> Path:
    """Return the resolved knowledge SQLite DB path."""
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    sdir = state_dir or resolve_state_dir()
    return sdir / "knowledge.db"


def resolve_work_db_path(
    db_path: str | Path | None = None, *, state_dir: Path | None = None
) -> Path:
    """Return the resolved work SQLite DB path."""
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    sdir = state_dir or resolve_state_dir()
    return sdir / "work.db"


def resolve_travel_db_path(
    db_path: str | Path | None = None, *, state_dir: Path | None = None
) -> Path:
    """Return the resolved travel SQLite DB path."""
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    sdir = state_dir or resolve_state_dir()
    return sdir / "travel.db"


def resolve_antahkarana_db_path(
    db_path: str | Path | None = None, *, state_dir: Path | None = None
) -> Path:
    """Return the resolved Antahkarana SQLite DB path (antahkarana.db inside state_dir)."""
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    sdir = state_dir or resolve_state_dir()
    return sdir / "antahkarana.db"


def resolve_chroma_dir(
    chroma_dir: str | Path | None = None, *, state_dir: Path | None = None
) -> Path:
    """Return the resolved Chroma vector-store directory."""
    if chroma_dir is not None:
        return Path(chroma_dir).expanduser().resolve()
    sdir = state_dir or resolve_state_dir()
    return sdir / "chroma"
