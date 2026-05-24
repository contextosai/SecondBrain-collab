"""Profile-scoped resolution of the kernel's on-disk home directory.

Every subsystem that persists state (sessions, caches, logs, plugin
overrides) needs the same answer to one question: *which directory*
am I writing under right now? Hardcoding ``~/.secondbrain`` in fifty
modules makes multi-instance setups (one user with a personal vault
and a separate work vault, or a developer iterating on a fresh
profile alongside their main one) painful — every command has to
remember to pass overrides, and any module that forgets writes into
the wrong profile.

:class:`KernelHome` is one explicit object that resolves the root
*once*, exposes the canonical subpaths (``state_dir``, ``logs_dir``,
``cache_dir``, ``sessions_dir``), and creates them on demand. Every
subsystem accepts a :class:`KernelHome` (or pulls the default
:func:`current_kernel_home`) instead of recomputing the path
themselves.

Resolution precedence (highest first):

1. The ``root_override`` argument to :meth:`KernelHome.resolve`.
2. The ``SB_HOME`` environment variable.
3. ``$XDG_DATA_HOME/secondbrain`` when ``XDG_DATA_HOME`` is set.
4. ``~/.secondbrain``.

A *profile* is appended as a child of the root so multiple profiles
share an ancestor on disk (useful for backups). ``None`` and empty
string both mean "default profile" → no child segment is added.

The resolver is deliberately import-time-safe: no I/O happens until
:meth:`ensure` is called explicitly. That matters because the kernel
gets imported from CLI entry points where ``HOME`` may not yet be
fully configured.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

__all__ = [
    "DEFAULT_PROFILE",
    "KernelHome",
    "current_kernel_home",
    "set_current_kernel_home",
]


DEFAULT_PROFILE = "default"
"""Marker used when the caller hasn't picked a profile."""


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class KernelHome:
    """Resolved on-disk layout for a single SecondBrain profile.

    All paths are :class:`pathlib.Path` and absolute. Frozen so it can
    be shared across threads without locks.
    """

    root: Path
    """The profile-scoped root, e.g. ``~/.secondbrain/work``."""

    profile: str
    """Profile name (``"default"`` for unscoped)."""

    state_dir: Path
    """Durable per-instance state (sessions DB, ledgers, indexes)."""

    cache_dir: Path
    """Ephemeral caches (token caches, model metadata, etc.)."""

    logs_dir: Path
    """Per-profile log files."""

    sessions_dir: Path
    """Session-specific artifact directories."""

    plugins_dir: Path
    """User plugin overrides scoped to this profile."""

    extras: dict[str, Path] = field(default_factory=dict)
    """Caller-defined named subpaths. Populated via
    :meth:`with_subpath`."""

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def resolve(
        cls,
        profile: str | None = None,
        *,
        env: Mapping[str, str] | None = None,
        root_override: str | Path | None = None,
    ) -> "KernelHome":
        """Resolve the home for *profile* (or the default profile).

        Resolution precedence:

        1. ``root_override`` (caller-supplied)
        2. ``SB_HOME`` env var
        3. ``$XDG_DATA_HOME/secondbrain`` when set
        4. ``~/.secondbrain``

        No directories are created — call :meth:`ensure` for that.
        """

        env = env if env is not None else os.environ
        base = cls._resolve_base(env=env, root_override=root_override)
        prof = _normalize_profile(profile)
        root = base if prof == DEFAULT_PROFILE else base / prof

        return cls(
            root=root,
            profile=prof,
            state_dir=root / "state",
            cache_dir=root / "cache",
            logs_dir=root / "logs",
            sessions_dir=root / "sessions",
            plugins_dir=root / "plugins",
        )

    @staticmethod
    def _resolve_base(
        *,
        env: Mapping[str, str],
        root_override: str | Path | None,
    ) -> Path:
        if root_override is not None:
            return Path(root_override).expanduser().resolve()
        sb_home = env.get("SB_HOME") or env.get("SECONDBRAIN_HOME")
        if sb_home:
            return Path(sb_home).expanduser().resolve()
        xdg = env.get("XDG_DATA_HOME")
        if xdg:
            return (Path(xdg).expanduser() / "secondbrain").resolve()
        home = env.get("HOME") or env.get("USERPROFILE") or str(Path.home())
        return (Path(home).expanduser() / ".secondbrain").resolve()

    # ------------------------------------------------------------------
    # Filesystem
    # ------------------------------------------------------------------

    def ensure(self) -> "KernelHome":
        """Create every known subdirectory. Idempotent."""

        for path in self._all_paths():
            path.mkdir(parents=True, exist_ok=True)
        return self

    def with_subpath(self, name: str, *parts: str) -> "KernelHome":
        """Return a copy with an additional named subpath registered.

        Useful for subsystems that own their own subtree::

            home = current_kernel_home().with_subpath(
                "vector_index", "memory", "vectors"
            )
            home.extras["vector_index"]  # → <root>/memory/vectors

        ``ensure()`` on the returned home will create this path too.
        """

        if not name:
            raise ValueError("subpath name must be non-empty")
        extra_path = self.root.joinpath(*parts) if parts else self.root / name
        new_extras = dict(self.extras)
        new_extras[name] = extra_path
        return KernelHome(
            root=self.root,
            profile=self.profile,
            state_dir=self.state_dir,
            cache_dir=self.cache_dir,
            logs_dir=self.logs_dir,
            sessions_dir=self.sessions_dir,
            plugins_dir=self.plugins_dir,
            extras=new_extras,
        )

    def subpath(self, *parts: str) -> Path:
        """Return ``root / parts...`` without registering it."""

        return self.root.joinpath(*parts)

    def _all_paths(self) -> list[Path]:
        return [
            self.root,
            self.state_dir,
            self.cache_dir,
            self.logs_dir,
            self.sessions_dir,
            self.plugins_dir,
            *self.extras.values(),
        ]


# ---------------------------------------------------------------------------
# Process-wide current home
# ---------------------------------------------------------------------------


# Optional process singleton so call sites that genuinely cannot
# accept a KernelHome argument (rare, but it happens — logging
# configuration at import time, for instance) can still get the
# right path. Setting and getting are separate so tests can swap
# without trampling production state.

_current_home: KernelHome | None = None
_current_lock = threading.Lock()


def current_kernel_home() -> KernelHome:
    """Return the process-wide :class:`KernelHome`, resolving on first use."""

    global _current_home
    with _current_lock:
        if _current_home is None:
            _current_home = KernelHome.resolve()
        return _current_home


def set_current_kernel_home(home: KernelHome | None) -> None:
    """Install *home* as the process-wide current home.

    Pass ``None`` to reset (next call to :func:`current_kernel_home`
    will re-resolve from the environment). Intended for entry-point
    bootstrap code and tests — not for hot paths.
    """

    global _current_home
    with _current_lock:
        _current_home = home


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalize_profile(profile: str | None) -> str:
    if profile is None:
        return DEFAULT_PROFILE
    stripped = profile.strip()
    if not stripped:
        return DEFAULT_PROFILE
    # Reject path-traversal attempts up front — a profile is a single
    # directory name, never a path. Allowing slashes here would let
    # ``profile="../other"`` escape its parent.
    if any(c in stripped for c in ("/", "\\", "\x00")) or stripped in {".", ".."}:
        raise ValueError(f"profile name {profile!r} must not contain path separators")
    return stripped
