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


# Argument names commonly carrying file-mutation targets. A generic capturer
# can only guess which args are paths; this covers the conventional names used
# across SecondBrain's file-writing tools. Tools with unusual arg names should
# surface ``__prior_value_hash__`` in their ToolResult.data instead.
_DEFAULT_PATH_ARG_NAMES: tuple[str, ...] = (
    "path",
    "paths",
    "file",
    "files",
    "target",
    "targets",
    "dest",
    "destination",
    "output",
    "out_path",
)


class CheckpointPriorValueCapturer:
    """A :class:`~brain.kernel.reversibility.PriorValueCapturer` backed by file
    checkpoints.

    Implements the kernel's structural ``capture(tool_id, args) -> str``
    protocol by snapshotting any path-like arguments *before* a reversible
    LOCAL_WRITE mutation runs, returning the durable ``checkpoint_id`` as the
    recovery handle (the recovery loop rewinds via ``FileCheckpointManager.rewind``).
    Returns ``""`` when no path-like argument is present — never raises, so a
    miss degrades to "no prior value captured" rather than breaking the call.
    """

    def __init__(
        self,
        *,
        state_dir: str | None = None,
        path_arg_names: tuple[str, ...] = _DEFAULT_PATH_ARG_NAMES,
    ) -> None:
        self._state_dir = state_dir
        self._path_arg_names = path_arg_names

    def _extract_paths(self, args: Mapping[str, Any]) -> list[str]:
        out: list[str] = []
        for name in self._path_arg_names:
            if name not in args:
                continue
            value = args[name]
            if isinstance(value, (list, tuple)):
                out.extend(str(v) for v in value if v)
            elif value:
                out.append(str(value))
        return out

    def capture(self, tool_id: str, args: Mapping[str, Any]) -> str:
        paths = self._extract_paths(args)
        if not paths:
            return ""
        try:
            manifest = create_mutation_checkpoint(
                paths,
                state_dir=self._state_dir,
                label=f"reversal:{tool_id}",
                metadata={"tool_id": tool_id},
            )
        except Exception:  # noqa: BLE001  # capture is best-effort
            return ""
        return getattr(manifest, "checkpoint_id", "") if manifest is not None else ""
