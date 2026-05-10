"""Unified filesystem + exec abstraction for agent runs.

A ``SessionEnv`` is the bounded environment in which an agent (or any tool)
performs side effects: reading and writing files, listing directories,
creating sub-paths, and running short subprocess commands. Every concrete
implementation honours the same Protocol so callers can swap freely between:

* :class:`LocalSessionEnv`     — real on-disk root (default for ``sb`` runs)
* :class:`InMemorySessionEnv`  — pure dict-backed sandbox for tests + CI

The interface is small on purpose. Higher-level ergonomics belong in the
caller; the env contract is just the primitives:

* ``read_file(path) -> str``
* ``write_file(path, content)``
* ``stat(path) -> EnvStat | None``
* ``listdir(path) -> list[str]``
* ``mkdir(path, parents=True)``
* ``rm(path, recursive=False)``
* ``exec(argv, ...) -> ExecResult``    — local only, raises on InMemoryEnv
* ``scope(subpath) -> SessionEnv``     — child env rooted at subpath

All paths are interpreted relative to the env's root and are not allowed to
escape it. Absolute paths and paths containing ``..`` segments raise
:class:`SessionEnvPathError` — the env is the trust boundary.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable, Protocol, runtime_checkable


__all__ = [
    "EnvStat",
    "ExecResult",
    "SessionEnv",
    "SessionEnvPathError",
    "SessionEnvExecNotSupported",
    "LocalSessionEnv",
    "InMemorySessionEnv",
]


# ---------------------------------------------------------------------------
# Errors and value objects
# ---------------------------------------------------------------------------


class SessionEnvPathError(ValueError):
    """Raised when a caller-supplied path would escape the env root."""


class SessionEnvExecNotSupported(RuntimeError):
    """Raised when an env doesn't support subprocess execution (e.g. in-memory)."""


@dataclass(frozen=True)
class EnvStat:
    """Lightweight stat result. Avoids leaking ``os.stat_result`` across envs."""

    is_file: bool
    is_dir: bool
    size: int = 0


@dataclass(frozen=True)
class ExecResult:
    """Result of a subprocess invocation."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


# ---------------------------------------------------------------------------
# Path normalisation
# ---------------------------------------------------------------------------


def _normalise_relative(path: str) -> PurePosixPath:
    """Validate *path* and return it as a normalised POSIX-style relative path.

    Rejects absolute paths and any path that escapes the root via ``..``.
    Empty / ``"."`` collapses to ``PurePosixPath("")``.
    """
    if path is None:
        raise SessionEnvPathError("path must not be None")
    raw = str(path).strip()
    if raw in ("", "."):
        return PurePosixPath("")
    p = PurePosixPath(raw.replace(os.sep, "/"))
    if p.is_absolute():
        raise SessionEnvPathError(f"absolute paths not allowed: {raw!r}")
    parts: list[str] = []
    for seg in p.parts:
        if seg in (".",):
            continue
        if seg == "..":
            raise SessionEnvPathError(f"path escapes env root: {raw!r}")
        parts.append(seg)
    return PurePosixPath(*parts) if parts else PurePosixPath("")


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class SessionEnv(Protocol):
    """Bounded filesystem + exec environment for an agent run."""

    @property
    def root(self) -> str: ...

    def read_file(self, path: str) -> str: ...

    def write_file(self, path: str, content: str) -> None: ...

    def stat(self, path: str) -> EnvStat | None: ...

    def listdir(self, path: str = "") -> list[str]: ...

    def mkdir(self, path: str, *, parents: bool = True) -> None: ...

    def rm(self, path: str, *, recursive: bool = False) -> None: ...

    def exec(
        self,
        argv: list[str],
        *,
        cwd: str = "",
        env: dict[str, str] | None = None,
        timeout_s: float | None = None,
        input_text: str | None = None,
    ) -> ExecResult: ...

    def scope(self, subpath: str) -> "SessionEnv": ...


# ---------------------------------------------------------------------------
# LocalSessionEnv
# ---------------------------------------------------------------------------


class LocalSessionEnv:
    """A ``SessionEnv`` rooted at a directory on the real filesystem.

    The constructor resolves *root* and refuses to touch anything outside it.
    ``mkdir`` creates the root if it doesn't already exist when
    ``create_root=True`` (default).
    """

    def __init__(self, root: str | os.PathLike[str], *, create_root: bool = True) -> None:
        resolved = Path(root).expanduser().resolve()
        if create_root:
            resolved.mkdir(parents=True, exist_ok=True)
        elif not resolved.is_dir():
            raise SessionEnvPathError(f"root does not exist: {resolved}")
        self._root = resolved

    # ---- helpers ----------------------------------------------------------

    @property
    def root(self) -> str:
        return str(self._root)

    def _resolve(self, path: str) -> Path:
        rel = _normalise_relative(path)
        candidate = (self._root / Path(*rel.parts)).resolve() if rel.parts else self._root
        try:
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise SessionEnvPathError(f"path escapes env root: {path!r}") from exc
        return candidate

    # ---- file ops ---------------------------------------------------------

    def read_file(self, path: str) -> str:
        return self._resolve(path).read_text(encoding="utf-8")

    def write_file(self, path: str, content: str) -> None:
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def stat(self, path: str) -> EnvStat | None:
        target = self._resolve(path)
        if not target.exists():
            return None
        info = target.stat()
        return EnvStat(
            is_file=target.is_file(),
            is_dir=target.is_dir(),
            size=info.st_size,
        )

    def listdir(self, path: str = "") -> list[str]:
        target = self._resolve(path)
        if not target.is_dir():
            raise SessionEnvPathError(f"not a directory: {path!r}")
        return sorted(entry.name for entry in target.iterdir())

    def mkdir(self, path: str, *, parents: bool = True) -> None:
        target = self._resolve(path)
        target.mkdir(parents=parents, exist_ok=True)

    def rm(self, path: str, *, recursive: bool = False) -> None:
        target = self._resolve(path)
        if target == self._root:
            raise SessionEnvPathError("refusing to remove env root")
        if not target.exists():
            return
        if target.is_dir():
            if not recursive:
                raise SessionEnvPathError(f"path is a directory; pass recursive=True: {path!r}")
            shutil.rmtree(target)
        else:
            target.unlink()

    # ---- exec -------------------------------------------------------------

    def exec(
        self,
        argv: list[str],
        *,
        cwd: str = "",
        env: dict[str, str] | None = None,
        timeout_s: float | None = None,
        input_text: str | None = None,
    ) -> ExecResult:
        if not argv:
            raise ValueError("argv must be non-empty")
        run_cwd = self._resolve(cwd) if cwd else self._root
        merged_env: dict[str, str] | None
        if env is None:
            merged_env = None
        else:
            merged_env = dict(os.environ)
            merged_env.update(env)
        try:
            completed = subprocess.run(  # noqa: S603 — argv is a list (no shell)
                list(argv),
                cwd=str(run_cwd),
                env=merged_env,
                input=input_text,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            return ExecResult(
                returncode=completed.returncode,
                stdout=completed.stdout or "",
                stderr=completed.stderr or "",
            )
        except subprocess.TimeoutExpired as exc:
            return ExecResult(
                returncode=-1,
                stdout=(exc.stdout or b"").decode("utf-8", errors="replace")
                if isinstance(exc.stdout, (bytes, bytearray))
                else (exc.stdout or ""),
                stderr=(exc.stderr or b"").decode("utf-8", errors="replace")
                if isinstance(exc.stderr, (bytes, bytearray))
                else (exc.stderr or ""),
                timed_out=True,
            )

    # ---- scoping ----------------------------------------------------------

    def scope(self, subpath: str) -> "LocalSessionEnv":
        target = self._resolve(subpath)
        target.mkdir(parents=True, exist_ok=True)
        return LocalSessionEnv(target, create_root=False)


# ---------------------------------------------------------------------------
# InMemorySessionEnv
# ---------------------------------------------------------------------------


@dataclass
class _InMemoryNode:
    is_dir: bool
    content: str = ""
    children: dict[str, "_InMemoryNode"] = field(default_factory=dict)


class InMemorySessionEnv:
    """A SessionEnv backed by a dict tree. No real filesystem, no subprocess.

    Useful for unit tests, ephemeral planning, or sandboxed dry-runs.
    """

    def __init__(self, *, root: str = "/in-memory") -> None:
        self._root_label = root
        self._tree = _InMemoryNode(is_dir=True)

    @property
    def root(self) -> str:
        return self._root_label

    # ---- helpers ----------------------------------------------------------

    def _walk(self, path: str, *, create_dirs: bool = False) -> _InMemoryNode | None:
        rel = _normalise_relative(path)
        node = self._tree
        for seg in rel.parts:
            child = node.children.get(seg)
            if child is None:
                if not create_dirs:
                    return None
                child = _InMemoryNode(is_dir=True)
                node.children[seg] = child
            node = child
        return node

    def _parent_and_name(self, path: str) -> tuple[_InMemoryNode, str]:
        rel = _normalise_relative(path)
        if not rel.parts:
            raise SessionEnvPathError("path must not refer to env root")
        parent_path = PurePosixPath(*rel.parts[:-1])
        parent = self._walk(str(parent_path), create_dirs=True)
        assert parent is not None and parent.is_dir
        return parent, rel.parts[-1]

    # ---- file ops ---------------------------------------------------------

    def read_file(self, path: str) -> str:
        node = self._walk(path)
        if node is None or node.is_dir:
            raise FileNotFoundError(path)
        return node.content

    def write_file(self, path: str, content: str) -> None:
        parent, name = self._parent_and_name(path)
        existing = parent.children.get(name)
        if existing is not None and existing.is_dir:
            raise SessionEnvPathError(f"path is a directory: {path!r}")
        parent.children[name] = _InMemoryNode(is_dir=False, content=content)

    def stat(self, path: str) -> EnvStat | None:
        node = self._walk(path)
        if node is None:
            return None
        return EnvStat(
            is_file=not node.is_dir,
            is_dir=node.is_dir,
            size=len(node.content) if not node.is_dir else 0,
        )

    def listdir(self, path: str = "") -> list[str]:
        node = self._walk(path)
        if node is None or not node.is_dir:
            raise SessionEnvPathError(f"not a directory: {path!r}")
        return sorted(node.children.keys())

    def mkdir(self, path: str, *, parents: bool = True) -> None:
        rel = _normalise_relative(path)
        if not rel.parts:
            return
        if parents:
            self._walk(path, create_dirs=True)
            return
        parent_path = PurePosixPath(*rel.parts[:-1])
        parent = self._walk(str(parent_path))
        if parent is None or not parent.is_dir:
            raise SessionEnvPathError(f"parent missing: {path!r}")
        existing = parent.children.get(rel.parts[-1])
        if existing is None:
            parent.children[rel.parts[-1]] = _InMemoryNode(is_dir=True)
        elif not existing.is_dir:
            raise SessionEnvPathError(f"path exists and is a file: {path!r}")

    def rm(self, path: str, *, recursive: bool = False) -> None:
        rel = _normalise_relative(path)
        if not rel.parts:
            raise SessionEnvPathError("refusing to remove env root")
        parent_path = PurePosixPath(*rel.parts[:-1])
        parent = self._walk(str(parent_path))
        if parent is None:
            return
        node = parent.children.get(rel.parts[-1])
        if node is None:
            return
        if node.is_dir and node.children and not recursive:
            raise SessionEnvPathError(
                f"directory not empty; pass recursive=True: {path!r}"
            )
        del parent.children[rel.parts[-1]]

    def exec(
        self,
        argv: list[str],
        *,
        cwd: str = "",
        env: dict[str, str] | None = None,
        timeout_s: float | None = None,
        input_text: str | None = None,
    ) -> ExecResult:
        raise SessionEnvExecNotSupported(
            "InMemorySessionEnv does not support subprocess execution; use LocalSessionEnv"
        )

    def scope(self, subpath: str) -> "InMemorySessionEnv":
        rel = _normalise_relative(subpath)
        if not rel.parts:
            return self
        # Ensure the subdir exists, then return a child view rooted there.
        self._walk(subpath, create_dirs=True)
        child = InMemorySessionEnv(root=f"{self._root_label}/{rel.as_posix()}")
        node = self._walk(subpath)
        assert node is not None and node.is_dir
        child._tree = node
        return child


# ---------------------------------------------------------------------------
# Convenience constructors
# ---------------------------------------------------------------------------


def make_local_env(root: str | os.PathLike[str]) -> LocalSessionEnv:
    """Build a ``LocalSessionEnv`` rooted at *root*. Creates the dir if missing."""
    return LocalSessionEnv(root, create_root=True)


def make_in_memory_env(*, seed_files: Iterable[tuple[str, str]] | None = None) -> InMemorySessionEnv:
    """Build an ``InMemorySessionEnv`` optionally pre-seeded with files."""
    env = InMemorySessionEnv()
    for path, content in seed_files or ():
        env.write_file(path, content)
    return env
