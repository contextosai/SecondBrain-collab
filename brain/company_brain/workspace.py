"""Workspace registry for Company Brain.

A Company Brain *workspace* is a tenant of the shared SecondBrain substrate
(memory store, decision catalog, context-pack service). Each workspace carries:

* an identifier propagated through ``metadata["workspace_id"]`` on long-term
  memories, source-evidence units, and decision records;
* a root path the local file connector ingests from;
* a list of enabled connector names (slack, github, gmail, …);
* a default sensitivity floor (workspace baseline).

The registry is intentionally a small JSON file under
``<state_dir>/company_brain/workspaces.json`` — no new SQLite schema is
introduced. Concurrency is single-writer; callers serialise their own writes.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from .policies import SensitivityLevel

_WORKSPACE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_REGISTRY_FILENAME = "workspaces.json"
_REGISTRY_SUBDIR = "company_brain"


@dataclass(frozen=True)
class CompanyBrainWorkspaceConfig:
    """Declarative workspace configuration.

    Attributes:
        workspace_id: kebab-case identifier (``acme-platform``).
        name: human-readable name.
        root_path: source-of-truth filesystem root (local docs / vault).
        connectors: enabled connector names — see ``brain/connectors/``.
        sensitivity_floor: workspace baseline sensitivity tier.
        owner: optional owning entity (team, person handle).
        description: free-form note shown in ``sb company-brain workspaces``.
    """

    workspace_id: str
    name: str
    root_path: str
    connectors: tuple[str, ...] = field(default_factory=tuple)
    sensitivity_floor: SensitivityLevel = SensitivityLevel.INTERNAL
    owner: str | None = None
    description: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["sensitivity_floor"] = int(self.sensitivity_floor)
        payload["connectors"] = list(self.connectors)
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> "CompanyBrainWorkspaceConfig":
        workspace_id = str(payload.get("workspace_id", ""))
        _validate_workspace_id(workspace_id)
        connectors = payload.get("connectors") or []
        if not isinstance(connectors, list):
            raise ValueError("workspace.connectors must be a list")
        sensitivity = payload.get("sensitivity_floor", int(SensitivityLevel.INTERNAL))
        try:
            sensitivity_level = SensitivityLevel(int(sensitivity))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid sensitivity_floor: {sensitivity!r}") from exc
        return cls(
            workspace_id=workspace_id,
            name=str(payload.get("name") or workspace_id),
            root_path=str(payload.get("root_path") or ""),
            connectors=tuple(str(c) for c in connectors),
            sensitivity_floor=sensitivity_level,
            owner=_optional_str(payload.get("owner")),
            description=_optional_str(payload.get("description")),
        )


class CompanyBrainWorkspaceRegistry:
    """JSON-backed registry of :class:`CompanyBrainWorkspaceConfig`.

    The registry is loaded lazily on every read so external edits (e.g. a
    ``sb company-brain workspaces add`` call from a different process) are
    visible without restart.
    """

    def __init__(self, state_dir: Path | str):
        self._state_dir = Path(state_dir).expanduser()

    @property
    def path(self) -> Path:
        return self._state_dir / _REGISTRY_SUBDIR / _REGISTRY_FILENAME

    def list(self) -> list[CompanyBrainWorkspaceConfig]:
        payload = self._read()
        out: list[CompanyBrainWorkspaceConfig] = []
        for entry in payload.get("workspaces", []):
            try:
                out.append(CompanyBrainWorkspaceConfig.from_dict(entry))
            except Exception:
                continue
        out.sort(key=lambda w: w.workspace_id)
        return out

    def get(self, workspace_id: str) -> CompanyBrainWorkspaceConfig | None:
        _validate_workspace_id(workspace_id)
        for entry in self.list():
            if entry.workspace_id == workspace_id:
                return entry
        return None

    def upsert(self, workspace: CompanyBrainWorkspaceConfig) -> CompanyBrainWorkspaceConfig:
        _validate_workspace_id(workspace.workspace_id)
        items = {ws.workspace_id: ws for ws in self.list()}
        items[workspace.workspace_id] = workspace
        self._write(items.values())
        return workspace

    def remove(self, workspace_id: str) -> bool:
        _validate_workspace_id(workspace_id)
        items = {ws.workspace_id: ws for ws in self.list()}
        if workspace_id not in items:
            return False
        del items[workspace_id]
        self._write(items.values())
        return True

    # ── internals ────────────────────────────────────────────────────────

    def _read(self) -> dict[str, object]:
        if not self.path.exists():
            return {"workspaces": []}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"workspaces": []}

    def _write(self, items: Iterable[CompanyBrainWorkspaceConfig]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"workspaces": [ws.to_dict() for ws in items]}
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)


def workspace_metadata(workspace_id: str) -> dict[str, str]:
    """Metadata patch used when writing memories / decisions / source-evidence.

    Stamping every record with ``workspace_id`` lets the existing
    :class:`~brain.memory.store.MemoryStore` filter return only that
    workspace's rows via ``metadata_filter={"workspace_id": ...}``.
    """
    _validate_workspace_id(workspace_id)
    return {"workspace_id": workspace_id, "tenant": "company_brain"}


def workspace_storage_dir(state_dir: Path | str, workspace_id: str) -> Path:
    """Return the dedicated storage root for one Company Brain workspace.

    Layout::

        <state_dir>/company_brain/<workspace_id>/
            memory.db        — MemoryStore (LTM + source evidence + FTS)
            knowledge.db     — DecisionCatalog (company.* namespace)
            vectors/         — VectorStore persist root (lancedb/sqlite-vec/…)
            baselines/       — compile-baseline JSON snapshots

    Each workspace gets its own SQLite files so reads and writes are
    physically isolated from the global SecondBrain memory store. The
    workspace_id is validated, so the path is always safe to materialise.
    """
    _validate_workspace_id(workspace_id)
    root = Path(state_dir).expanduser() / _REGISTRY_SUBDIR / workspace_id
    return root


def workspace_memory_db(state_dir: Path | str, workspace_id: str) -> Path:
    """Return the per-workspace MemoryStore path."""
    return workspace_storage_dir(state_dir, workspace_id) / "memory.db"


def workspace_knowledge_db(state_dir: Path | str, workspace_id: str) -> Path:
    """Return the per-workspace DecisionCatalog path."""
    return workspace_storage_dir(state_dir, workspace_id) / "knowledge.db"


def workspace_vector_root(state_dir: Path | str, workspace_id: str) -> Path:
    """Return the per-workspace vector backend persist root."""
    return workspace_storage_dir(state_dir, workspace_id) / "vectors"


def ensure_workspace_storage(state_dir: Path | str, workspace_id: str) -> Path:
    """Materialise the workspace storage directory and run migrations.

    Idempotent — safe to call on every adapter construction. Returns the
    storage root for callers that want to log it.
    """
    root = workspace_storage_dir(state_dir, workspace_id)
    root.mkdir(parents=True, exist_ok=True)
    (root / "vectors").mkdir(parents=True, exist_ok=True)
    (root / "baselines").mkdir(parents=True, exist_ok=True)

    # Migrations are idempotent. Run them lazily so unit tests with fake
    # backends don't pay the cost.
    try:
        from brain.db.migrator import run_migrations

        run_migrations(workspace_memory_db(state_dir, workspace_id))
        run_migrations(workspace_knowledge_db(state_dir, workspace_id))
    except Exception:
        # Migration failures should be surfaced explicitly by the caller
        # (the adapter raises a RuntimeError on first read/write). We
        # swallow here so workspace_storage_dir() callers can still inspect
        # the path during dry-run flows.
        pass
    return root


def _validate_workspace_id(value: str) -> None:
    if not isinstance(value, str) or not _WORKSPACE_ID_RE.match(value):
        raise ValueError("workspace_id must match ^[a-z][a-z0-9_-]{1,63}$ (got %r)" % (value,))


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "CompanyBrainWorkspaceConfig",
    "CompanyBrainWorkspaceRegistry",
    "ensure_workspace_storage",
    "workspace_knowledge_db",
    "workspace_memory_db",
    "workspace_metadata",
    "workspace_storage_dir",
    "workspace_vector_root",
]
