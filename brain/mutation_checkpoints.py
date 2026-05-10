"""Shared helpers for checkpointing file mutations before they happen."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

from brain.config import get_repo_root, get_vault_dir


def create_mutation_checkpoint(
    paths: Iterable[Path | str],
    *,
    state_dir: Path | str | None = None,
    label: str = "",
    metadata: Mapping[str, Any] | None = None,
    default_root: Path | str | None = None,
):
    """Create a durable checkpoint for concrete file-mutation targets.

    This helper keeps mutation-time checkpointing tolerant of valid local write
    targets outside the repo/vault by adding each target's parent as an allowed
    checkpoint root. Rewind is still constrained to the explicit paths captured
    in the manifest.
    """

    requested = [Path(path).expanduser() for path in paths]
    if not requested:
        return None

    base = Path(default_root or Path.cwd()).expanduser().resolve(strict=False)
    resolved: list[Path] = []
    roots: dict[str, Path] = {
        "repo": get_repo_root().expanduser().resolve(strict=False),
        "vault": get_vault_dir().expanduser().resolve(strict=False),
        "cwd": Path.cwd().expanduser().resolve(strict=False),
        "default": base,
    }
    for index, raw_path in enumerate(requested, start=1):
        path = raw_path if raw_path.is_absolute() else base / raw_path
        path = path.resolve(strict=False)
        resolved.append(path)
        roots[f"target_{index}"] = path if path.exists() and path.is_dir() else path.parent

    # Import lazily so foundational runtime modules can use this helper without
    # loading the full background-session package at import time.
    from brain.background_sessions.file_checkpoints import FileCheckpointManager

    manager = FileCheckpointManager(state_dir, roots=roots, default_root=base)
    return manager.create_checkpoint(resolved, label=label, metadata=metadata)
