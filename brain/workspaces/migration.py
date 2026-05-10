"""One-time migration from single-tenant layout to ``state/default`` + ``vault/default``.

Idempotent: a second call after a successful migration is a no-op and never
moves files. The function also seeds the workspace registry with a single
``default`` workspace pointing at the new directory locations.

Detection rule:

* If ``state/<DEFAULT>/`` already exists, treat the migration as done.
* Otherwise, treat any file or non-system subdirectory under ``state/`` as
  legacy single-tenant data and move it into ``state/<DEFAULT>/``. Same for
  ``vault/``.

System directories (those with names starting with ``_``) are left in place —
they're shared global state (e.g. ``state/_registry.db``, ``vault/_prompts``).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from .registry import DEFAULT_WORKSPACE_ID, WorkspaceRegistry


@dataclass(frozen=True)
class MigrationResult:
    """Outcome of :func:`migrate_to_default`."""

    state_dir: Path
    vault_dir: Path
    moved_state_entries: list[str]
    moved_vault_entries: list[str]
    workspace_seeded: bool
    already_migrated: bool


def migrate_to_default(
    state_dir: Path | str,
    vault_dir: Path | str,
    *,
    registry: Optional[WorkspaceRegistry] = None,
    workspace_id: str = DEFAULT_WORKSPACE_ID,
    skip_prefixes: Iterable[str] = ("_",),
    display_name: str = "Default Workspace",
) -> MigrationResult:
    """Move legacy single-tenant data into ``<root>/<workspace_id>/`` and seed registry.

    Parameters
    ----------
    state_dir, vault_dir:
        The two top-level data roots (the *parents* — not the per-workspace
        dirs themselves). After migration, the per-workspace dirs live at
        ``<state_dir>/<workspace_id>/`` and ``<vault_dir>/<workspace_id>/``.
    registry:
        Optional :class:`WorkspaceRegistry` to seed. If provided and the
        workspace_id is not yet registered, we add a row pointing to the
        moved-into directories.
    workspace_id:
        The slug to migrate into. Defaults to ``"default"``.
    skip_prefixes:
        Names starting with any of these prefixes are left in place. Defaults
        to ``("_",)`` so that ``_registry.db`` and ``_prompts/`` survive.

    Returns
    -------
    MigrationResult
        Counts of moved entries and whether the registry was seeded.
    """
    state_root = Path(state_dir)
    vault_root = Path(vault_dir)
    state_root.mkdir(parents=True, exist_ok=True)
    vault_root.mkdir(parents=True, exist_ok=True)

    target_state = state_root / workspace_id
    target_vault = vault_root / workspace_id

    already = target_state.exists() and target_vault.exists()

    moved_state = (
        []
        if target_state.exists()
        else _move_legacy_entries(state_root, target_state, skip_prefixes=skip_prefixes)
    )
    moved_vault = (
        []
        if target_vault.exists()
        else _move_legacy_entries(vault_root, target_vault, skip_prefixes=skip_prefixes)
    )
    target_state.mkdir(parents=True, exist_ok=True)
    target_vault.mkdir(parents=True, exist_ok=True)

    seeded = False
    if registry is not None:
        if registry.get_workspace(workspace_id) is None:
            registry.register_workspace(
                workspace_id,
                display_name=display_name,
                state_dir=target_state,
                vault_dir=target_vault,
                metadata={"seeded_by": "migrate_to_default"},
            )
            seeded = True

    return MigrationResult(
        state_dir=target_state,
        vault_dir=target_vault,
        moved_state_entries=moved_state,
        moved_vault_entries=moved_vault,
        workspace_seeded=seeded,
        already_migrated=already,
    )


def _move_legacy_entries(
    root: Path,
    target: Path,
    *,
    skip_prefixes: Iterable[str],
) -> list[str]:
    """Move every entry under ``root`` (except those starting with ``skip_prefixes``)
    into ``target``. Returns the names of moved entries.
    """
    skip = tuple(skip_prefixes)
    if not root.exists() or not root.is_dir():
        return []
    target.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for entry in sorted(root.iterdir()):
        name = entry.name
        if entry == target:
            continue
        if any(name.startswith(p) for p in skip):
            continue
        dest = target / name
        if dest.exists():
            # Conflict — leave the original untouched and continue. The caller
            # can manually resolve. We do NOT clobber.
            continue
        shutil.move(str(entry), str(dest))
        moved.append(name)
    return moved


__all__ = ["MigrationResult", "migrate_to_default"]
