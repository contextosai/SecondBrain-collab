"""Workspace registry (Phase 3 multi-tenancy).

A SQLite-backed catalog of workspaces and bearer tokens. Lives in a single
global file (``state/_registry.db``) — separate from per-workspace state so a
workspace state-dir can be wiped without losing token bindings, and so that
workspace lookup never depends on a workspace context being set yet.

Schema is intentionally narrow:

* ``workspaces`` — one row per workspace (slug, display name, dirs, metadata).
* ``tokens`` — one row per issued bearer token, storing the SHA-256 hash only.
  Raw tokens are returned to the caller exactly once at issue time and never
  persisted.

Auth is enforced at the middleware layer (``brain.workspaces.middleware``):

* token hash → workspace_id binding.
* allowed_actor_ids: when non-empty, the ``x-sb-actor-id`` header must match.
* revoked_at: revoked tokens fail lookup.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional


DEFAULT_WORKSPACE_ID = "default"
TOKEN_PREFIX = "ws_"
TOKEN_RANDOM_BYTES = 32

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id    TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    state_dir       TEXT NOT NULL,
    vault_dir       TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    metadata_json   TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS tokens (
    token_id                INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash              TEXT NOT NULL UNIQUE,
    workspace_id            TEXT NOT NULL,
    allowed_actor_ids_json  TEXT NOT NULL DEFAULT '[]',
    scopes_json             TEXT NOT NULL DEFAULT '[]',
    created_at              TEXT NOT NULL,
    last_used_at            TEXT,
    revoked_at              TEXT,
    FOREIGN KEY(workspace_id) REFERENCES workspaces(workspace_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_tokens_hash ON tokens(token_hash);
CREATE INDEX IF NOT EXISTS idx_tokens_workspace ON tokens(workspace_id);
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_isoformat(value: str | None) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def hash_token(raw_token: str) -> str:
    """Hash a raw bearer token with SHA-256 (hex digest).

    Tokens are never stored in the registry in raw form; only the hash. The
    middleware re-hashes the incoming bearer to look up the binding.
    """
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_token() -> str:
    """Generate a fresh bearer token of the form ``ws_<random>``."""
    return f"{TOKEN_PREFIX}{secrets.token_urlsafe(TOKEN_RANDOM_BYTES)}"


@dataclass(frozen=True)
class Workspace:
    """A registered workspace.

    ``state_dir`` and ``vault_dir`` are absolute paths to per-workspace data
    roots. They are not the *parents* — they are the per-workspace dirs
    themselves, e.g. ``state/team-platform/`` and ``vault/team-platform/``.
    """

    workspace_id: str
    display_name: str
    state_dir: Path
    vault_dir: Path
    created_at: datetime
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkspaceToken:
    """A registered bearer token binding (the hash, not the raw token)."""

    token_id: int
    token_hash: str
    workspace_id: str
    allowed_actor_ids: list[str]
    scopes: list[str]
    created_at: datetime
    last_used_at: Optional[datetime]
    revoked_at: Optional[datetime]

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


class WorkspaceRegistry:
    """SQLite-backed catalog of workspaces and tokens.

    Thread-safe via an internal lock; the registry is small enough that we do
    not need fine-grained connection pooling. The connection uses
    ``check_same_thread=False`` so the same registry instance can be used
    from a FastAPI worker pool.
    """

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._db_path),
            check_same_thread=False,
            isolation_level=None,  # autocommit; we wrap multi-stmt ops in transactions
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        with self._lock:
            self._conn.executescript(_SCHEMA_SQL)

    # ── lifecycle ────────────────────────────────────────────────────────

    @property
    def db_path(self) -> Path:
        return self._db_path

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    @contextmanager
    def _txn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield self._conn
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    # ── workspace CRUD ───────────────────────────────────────────────────

    def register_workspace(
        self,
        workspace_id: str,
        *,
        display_name: str | None = None,
        state_dir: Path | str | None = None,
        vault_dir: Path | str | None = None,
        metadata: dict[str, Any] | None = None,
        state_root: Path | str | None = None,
        vault_root: Path | str | None = None,
    ) -> Workspace:
        """Register a workspace.

        ``state_dir`` / ``vault_dir`` may be passed explicitly. Otherwise pass
        ``state_root`` / ``vault_root`` and we'll compute ``<root>/<id>/``.
        """
        wid = _validate_workspace_id(workspace_id)
        display = (display_name or wid).strip() or wid
        if state_dir is None:
            if state_root is None:
                raise ValueError("either state_dir or state_root is required")
            state_dir = Path(state_root) / wid
        if vault_dir is None:
            if vault_root is None:
                raise ValueError("either vault_dir or vault_root is required")
            vault_dir = Path(vault_root) / wid

        state_path = Path(state_dir)
        vault_path = Path(vault_dir)
        meta = dict(metadata or {})
        created = _utcnow()
        with self._txn() as conn:
            existing = conn.execute(
                "SELECT workspace_id FROM workspaces WHERE workspace_id = ?",
                (wid,),
            ).fetchone()
            if existing is not None:
                raise ValueError(f"workspace already exists: {wid}")
            conn.execute(
                "INSERT INTO workspaces (workspace_id, display_name, state_dir, vault_dir, "
                "created_at, metadata_json) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    wid,
                    display,
                    str(state_path),
                    str(vault_path),
                    _isoformat(created),
                    json.dumps(meta, sort_keys=True),
                ),
            )
        return Workspace(
            workspace_id=wid,
            display_name=display,
            state_dir=state_path,
            vault_dir=vault_path,
            created_at=created,
            metadata=meta,
        )

    def get_workspace(self, workspace_id: str) -> Optional[Workspace]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM workspaces WHERE workspace_id = ?",
                (workspace_id,),
            ).fetchone()
        return _row_to_workspace(row) if row is not None else None

    def list_workspaces(self) -> list[Workspace]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM workspaces ORDER BY workspace_id ASC"
            ).fetchall()
        return [_row_to_workspace(r) for r in rows]

    def delete_workspace(self, workspace_id: str) -> bool:
        """Delete a workspace and its tokens. Returns True if a row was removed."""
        with self._txn() as conn:
            cur = conn.execute(
                "DELETE FROM workspaces WHERE workspace_id = ?",
                (workspace_id,),
            )
            return cur.rowcount > 0

    # ── token CRUD ───────────────────────────────────────────────────────

    def issue_token(
        self,
        workspace_id: str,
        *,
        allowed_actor_ids: list[str] | None = None,
        scopes: list[str] | None = None,
    ) -> tuple[str, WorkspaceToken]:
        """Issue a fresh bearer token for ``workspace_id``.

        Returns ``(raw_token, token_record)``. The raw token is shown once and
        not stored — only its SHA-256 hash lands in the DB.
        """
        ws = self.get_workspace(workspace_id)
        if ws is None:
            raise ValueError(f"unknown workspace: {workspace_id}")
        raw = generate_token()
        token_hash = hash_token(raw)
        actors = list(allowed_actor_ids or [])
        scope_list = list(scopes or [])
        created = _utcnow()
        with self._txn() as conn:
            cur = conn.execute(
                "INSERT INTO tokens (token_hash, workspace_id, allowed_actor_ids_json, "
                "scopes_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    token_hash,
                    workspace_id,
                    json.dumps(actors),
                    json.dumps(scope_list),
                    _isoformat(created),
                ),
            )
            token_id = int(cur.lastrowid or 0)
        record = WorkspaceToken(
            token_id=token_id,
            token_hash=token_hash,
            workspace_id=workspace_id,
            allowed_actor_ids=actors,
            scopes=scope_list,
            created_at=created,
            last_used_at=None,
            revoked_at=None,
        )
        return raw, record

    def lookup_token(self, raw_token: str) -> Optional[WorkspaceToken]:
        """Look up a token by raw value (hashes it for the DB lookup).

        Returns None if no row matches *or* the row is revoked.
        """
        return self.lookup_token_hash(hash_token(raw_token))

    def lookup_token_hash(self, token_hash: str) -> Optional[WorkspaceToken]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tokens WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
        if row is None:
            return None
        record = _row_to_token(row)
        if record.revoked_at is not None:
            return None
        return record

    def touch_token(self, token_hash: str) -> None:
        """Update ``last_used_at`` for a token. Best-effort, never raises."""
        try:
            with self._lock:
                self._conn.execute(
                    "UPDATE tokens SET last_used_at = ? WHERE token_hash = ?",
                    (_isoformat(_utcnow()), token_hash),
                )
        except Exception:  # noqa: BLE001
            pass

    def revoke_token(self, token_id: int) -> bool:
        """Revoke a token by id. Returns True if a row changed."""
        now = _isoformat(_utcnow())
        with self._txn() as conn:
            cur = conn.execute(
                "UPDATE tokens SET revoked_at = ? WHERE token_id = ? AND revoked_at IS NULL",
                (now, token_id),
            )
            return cur.rowcount > 0

    def list_tokens(self, workspace_id: str | None = None) -> list[WorkspaceToken]:
        with self._lock:
            if workspace_id is None:
                rows = self._conn.execute("SELECT * FROM tokens ORDER BY token_id ASC").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tokens WHERE workspace_id = ? ORDER BY token_id ASC",
                    (workspace_id,),
                ).fetchall()
        return [_row_to_token(r) for r in rows]


# ── helpers ──────────────────────────────────────────────────────────────────


_VALID_SLUG_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-_")


def _validate_workspace_id(value: str) -> str:
    cleaned = (value or "").strip().lower()
    if not cleaned:
        raise ValueError("workspace_id must be non-empty")
    if len(cleaned) > 64:
        raise ValueError("workspace_id must be at most 64 characters")
    bad = set(cleaned) - _VALID_SLUG_CHARS
    if bad:
        raise ValueError(
            f"workspace_id contains invalid characters {sorted(bad)!r}; use [a-z0-9_-]"
        )
    if cleaned.startswith("-") or cleaned.startswith("_"):
        raise ValueError("workspace_id must start with a letter or digit")
    return cleaned


def _row_to_workspace(row: sqlite3.Row) -> Workspace:
    try:
        meta = json.loads(row["metadata_json"] or "{}")
    except json.JSONDecodeError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    created = _parse_isoformat(row["created_at"]) or _utcnow()
    return Workspace(
        workspace_id=str(row["workspace_id"]),
        display_name=str(row["display_name"]),
        state_dir=Path(row["state_dir"]),
        vault_dir=Path(row["vault_dir"]),
        created_at=created,
        metadata=meta,
    )


def _row_to_token(row: sqlite3.Row) -> WorkspaceToken:
    try:
        actors = json.loads(row["allowed_actor_ids_json"] or "[]")
    except json.JSONDecodeError:
        actors = []
    try:
        scopes = json.loads(row["scopes_json"] or "[]")
    except json.JSONDecodeError:
        scopes = []
    actors = [str(a) for a in (actors if isinstance(actors, list) else [])]
    scopes = [str(s) for s in (scopes if isinstance(scopes, list) else [])]
    return WorkspaceToken(
        token_id=int(row["token_id"]),
        token_hash=str(row["token_hash"]),
        workspace_id=str(row["workspace_id"]),
        allowed_actor_ids=actors,
        scopes=scopes,
        created_at=_parse_isoformat(row["created_at"]) or _utcnow(),
        last_used_at=_parse_isoformat(row["last_used_at"]),
        revoked_at=_parse_isoformat(row["revoked_at"]),
    )


__all__ = [
    "DEFAULT_WORKSPACE_ID",
    "TOKEN_PREFIX",
    "Workspace",
    "WorkspaceRegistry",
    "WorkspaceToken",
    "generate_token",
    "hash_token",
]
