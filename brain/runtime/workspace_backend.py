"""Workspace-backed file and execution primitives for agent tools."""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol, runtime_checkable

from brain.runtime.session_env import (
    EnvStat,
    ExecResult,
    LocalSessionEnv,
    SessionEnv,
)


class WorkspacePathError(ValueError):
    """Raised when a virtual workspace path is malformed or escapes its root."""


class WorkspaceOperationError(RuntimeError):
    """Raised when a workspace backend cannot complete a requested operation."""


@dataclass(frozen=True)
class WorkspaceEntry:
    """Directory entry returned by workspace listing and glob operations."""

    name: str
    path: str
    type: str
    size: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "path": self.path,
            "type": self.type,
            "size": self.size,
        }


@dataclass(frozen=True)
class WorkspaceWriteResult:
    """Result of a write operation."""

    path: str
    mode: str
    bytes_written: int
    created: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": True,
            "path": self.path,
            "mode": self.mode,
            "bytes_written": self.bytes_written,
            "created": self.created,
        }


@dataclass(frozen=True)
class WorkspaceEditResult:
    """Result of an exact edit operation."""

    path: str
    mode: str
    replacements: int = 0
    line: int | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "ok": True,
            "path": self.path,
            "mode": self.mode,
        }
        if self.replacements:
            payload["replacements"] = self.replacements
        if self.line is not None:
            payload["line"] = self.line
        return payload


@dataclass(frozen=True)
class WorkspaceSearchMatch:
    """Single text match returned by a workspace search."""

    path: str
    line: int
    content: str
    context_before: tuple[str, ...] = ()
    context_after: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "line": self.line,
            "content": self.content,
            "context_before": list(self.context_before),
            "context_after": list(self.context_after),
        }


@dataclass(frozen=True)
class WorkspaceSearchResult:
    """Search result envelope."""

    pattern: str
    matches: tuple[WorkspaceSearchMatch, ...]
    files_with_matches: int
    truncated: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "pattern": self.pattern,
            "matches": [match.to_dict() for match in self.matches],
            "total_matches": len(self.matches),
            "files_with_matches": self.files_with_matches,
            "truncated": self.truncated,
        }


@runtime_checkable
class WorkspaceBackend(Protocol):
    """Virtual workspace backend contract used by agent-facing tools."""

    @property
    def supports_execute(self) -> bool: ...

    def stat(self, path: str) -> EnvStat | None: ...

    def list(self, path: str = "", *, glob: str | None = None) -> list[WorkspaceEntry]: ...

    def read_text(self, path: str) -> str: ...

    def write_text(
        self,
        path: str,
        content: str,
        *,
        mode: str = "overwrite",
    ) -> WorkspaceWriteResult: ...

    def edit_text(
        self,
        path: str,
        *,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
        insert_line: int | None = None,
    ) -> WorkspaceEditResult: ...

    def glob(self, pattern: str, *, path: str = "") -> list[WorkspaceEntry]: ...

    def grep(
        self,
        pattern: str,
        *,
        path: str = "",
        glob: str | None = None,
        context_lines: int = 0,
        max_results: int = 50,
        case_insensitive: bool = False,
    ) -> WorkspaceSearchResult: ...

    def execute(
        self,
        argv: list[str],
        *,
        cwd: str = "",
        env: dict[str, str] | None = None,
        timeout_s: float | None = None,
        input_text: str | None = None,
    ) -> ExecResult: ...

    def resolve_local_path(self, path: str) -> Path | None: ...


def _clean_relative_path(path: str) -> str:
    raw = str(path or "").strip().replace("\\", "/")
    if raw in {"", ".", "/"}:
        return ""
    pure = PurePosixPath(raw)
    if pure.is_absolute():
        raise WorkspacePathError(f"absolute paths are only valid as virtual roots: {raw!r}")
    parts: list[str] = []
    for segment in pure.parts:
        if segment in {"", "."}:
            continue
        if segment == "..":
            raise WorkspacePathError(f"path escapes workspace root: {raw!r}")
        parts.append(segment)
    return PurePosixPath(*parts).as_posix() if parts else ""


def _join_relative(parent: str, child: str) -> str:
    parent = _clean_relative_path(parent)
    child = _clean_relative_path(child)
    if not parent:
        return child
    if not child:
        return parent
    return f"{parent}/{child}"


class SessionWorkspaceBackend:
    """Workspace backend implemented on top of a bounded ``SessionEnv``."""

    def __init__(self, env: SessionEnv, *, virtual_root: str = "/workspace") -> None:
        root = "/" + str(virtual_root or "workspace").strip("/")
        self._env = env
        self._virtual_root = root

    @property
    def supports_execute(self) -> bool:
        return isinstance(self._env, LocalSessionEnv)

    @property
    def virtual_root(self) -> str:
        return self._virtual_root

    def stat(self, path: str) -> EnvStat | None:
        return self._env.stat(self._relative_path(path))

    def list(self, path: str = "", *, glob: str | None = None) -> list[WorkspaceEntry]:
        rel = self._relative_path(path)
        entries: list[WorkspaceEntry] = []
        for name in self._env.listdir(rel):
            if glob and not fnmatch.fnmatch(name, glob):
                continue
            child_rel = _join_relative(rel, name)
            stat = self._env.stat(child_rel)
            if stat is None:
                continue
            entries.append(self._entry_for(name=name, rel_path=child_rel, stat=stat))
        return entries

    def read_text(self, path: str) -> str:
        stat = self._env.stat(self._relative_path(path))
        if stat is None:
            raise FileNotFoundError(path)
        if not stat.is_file:
            raise WorkspaceOperationError(f"not a file: {path!r}")
        return self._env.read_file(self._relative_path(path))

    def write_text(
        self,
        path: str,
        content: str,
        *,
        mode: str = "overwrite",
    ) -> WorkspaceWriteResult:
        rel = self._relative_path(path)
        if not rel:
            raise WorkspacePathError("path must not refer to a workspace root")
        if mode not in {"overwrite", "append", "create"}:
            raise WorkspaceOperationError(f"unsupported write mode: {mode!r}")
        existing = self._env.stat(rel)
        if existing is not None and existing.is_dir:
            raise WorkspaceOperationError(f"path is a directory: {path!r}")
        if mode == "create" and existing is not None:
            raise FileExistsError(path)
        created = existing is None
        incoming = content
        if mode == "append" and existing is not None:
            content = self._env.read_file(rel) + incoming
        self._env.write_file(rel, content)
        return WorkspaceWriteResult(
            path=self._format_path(rel),
            mode=mode,
            bytes_written=len(incoming.encode("utf-8")),
            created=created,
        )

    def edit_text(
        self,
        path: str,
        *,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
        insert_line: int | None = None,
    ) -> WorkspaceEditResult:
        rel = self._relative_path(path)
        content = self.read_text(rel)

        if not old_string and insert_line is not None:
            lines = content.splitlines(keepends=True)
            index = max(0, int(insert_line) - 1)
            insert_text = new_string if new_string.endswith("\n") else new_string + "\n"
            lines.insert(index, insert_text)
            self._env.write_file(rel, "".join(lines))
            return WorkspaceEditResult(
                path=self._format_path(rel),
                mode="insert",
                line=int(insert_line),
            )

        if not old_string:
            raise WorkspaceOperationError(
                "old_string is required for replace mode, or set insert_line for insert mode"
            )

        count = content.count(old_string)
        if count == 0:
            raise WorkspaceOperationError(f"old_string not found in {self._format_path(rel)}")
        if count > 1 and not replace_all:
            raise WorkspaceOperationError(
                f"old_string matches {count} locations in {self._format_path(rel)}; "
                "provide more context or set replace_all=true"
            )

        replacements = count if replace_all else 1
        updated = (
            content.replace(old_string, new_string)
            if replace_all
            else content.replace(old_string, new_string, 1)
        )
        self._env.write_file(rel, updated)
        return WorkspaceEditResult(
            path=self._format_path(rel),
            mode="replace",
            replacements=replacements,
        )

    def glob(self, pattern: str, *, path: str = "") -> list[WorkspaceEntry]:
        root = self._relative_path(path)
        cleaned_pattern = str(pattern or "").strip() or "**/*"
        matches: list[WorkspaceEntry] = []
        for rel, stat in self._walk(root):
            if not rel:
                continue
            display_rel = rel[len(root) :].lstrip("/") if root else rel
            if fnmatch.fnmatch(display_rel, cleaned_pattern) or fnmatch.fnmatch(
                rel, cleaned_pattern
            ):
                matches.append(
                    self._entry_for(
                        name=PurePosixPath(rel).name,
                        rel_path=rel,
                        stat=stat,
                    )
                )
        return matches

    def grep(
        self,
        pattern: str,
        *,
        path: str = "",
        glob: str | None = None,
        context_lines: int = 0,
        max_results: int = 50,
        case_insensitive: bool = False,
    ) -> WorkspaceSearchResult:
        if not pattern:
            raise WorkspaceOperationError("pattern is required")
        flags = re.IGNORECASE if case_insensitive else 0
        try:
            regex = re.compile(pattern, flags)
        except re.error as exc:
            raise WorkspaceOperationError(f"invalid regex: {exc}") from exc

        root = self._relative_path(path)
        matches: list[WorkspaceSearchMatch] = []
        files_with_matches: set[str] = set()
        truncated = False
        limit = max(1, int(max_results))
        context = max(0, int(context_lines))

        for rel, stat in self._walk(root):
            if not stat.is_file:
                continue
            display_rel = rel[len(root) :].lstrip("/") if root else rel
            if glob and not (fnmatch.fnmatch(display_rel, glob) or fnmatch.fnmatch(rel, glob)):
                continue
            try:
                lines = self._env.read_file(rel).splitlines()
            except UnicodeDecodeError:
                continue
            for index, line in enumerate(lines):
                if not regex.search(line):
                    continue
                if len(matches) >= limit:
                    truncated = True
                    break
                start = max(0, index - context)
                end = min(len(lines), index + context + 1)
                matches.append(
                    WorkspaceSearchMatch(
                        path=self._format_path(rel),
                        line=index + 1,
                        content=line.rstrip(),
                        context_before=tuple(item.rstrip() for item in lines[start:index]),
                        context_after=tuple(item.rstrip() for item in lines[index + 1 : end]),
                    )
                )
                files_with_matches.add(rel)
            if truncated:
                break

        return WorkspaceSearchResult(
            pattern=pattern,
            matches=tuple(matches),
            files_with_matches=len(files_with_matches),
            truncated=truncated,
        )

    def execute(
        self,
        argv: list[str],
        *,
        cwd: str = "",
        env: dict[str, str] | None = None,
        timeout_s: float | None = None,
        input_text: str | None = None,
    ) -> ExecResult:
        return self._env.exec(
            argv,
            cwd=self._relative_path(cwd),
            env=env,
            timeout_s=timeout_s,
            input_text=input_text,
        )

    def resolve_local_path(self, path: str) -> Path | None:
        if not isinstance(self._env, LocalSessionEnv):
            return None
        rel = self._relative_path(path)
        root = Path(self._env.root).resolve()
        candidate = (root / Path(rel)).resolve() if rel else root
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise WorkspacePathError(f"path escapes workspace root: {path!r}") from exc
        return candidate

    def _relative_path(self, path: str) -> str:
        raw = str(path or "").strip().replace("\\", "/")
        if raw in {"", ".", "/"}:
            return ""
        root_name = self._virtual_root.strip("/")
        if raw == self._virtual_root or raw == root_name:
            return ""
        if raw.startswith(self._virtual_root + "/"):
            raw = raw[len(self._virtual_root) + 1 :]
        elif raw.startswith(root_name + "/"):
            raw = raw[len(root_name) + 1 :]
        elif raw.startswith("/"):
            raise WorkspacePathError(f"path is outside {self._virtual_root}: {raw!r}")
        return _clean_relative_path(raw)

    def _format_path(self, rel_path: str) -> str:
        rel = _clean_relative_path(rel_path)
        return self._virtual_root if not rel else f"{self._virtual_root}/{rel}"

    def _entry_for(self, *, name: str, rel_path: str, stat: EnvStat) -> WorkspaceEntry:
        return WorkspaceEntry(
            name=name,
            path=self._format_path(rel_path),
            type="directory" if stat.is_dir else "file",
            size=stat.size,
        )

    def _walk(self, path: str = "") -> list[tuple[str, EnvStat]]:
        root = self._relative_path(path)
        start = self._env.stat(root)
        if start is None:
            raise FileNotFoundError(path)
        results: list[tuple[str, EnvStat]] = [(root, start)]
        if not start.is_dir:
            return results
        for name in self._env.listdir(root):
            child = _join_relative(root, name)
            stat = self._env.stat(child)
            if stat is None:
                continue
            results.extend(self._walk(child))
        return results


__all__ = [
    "SessionWorkspaceBackend",
    "WorkspaceBackend",
    "WorkspaceEditResult",
    "WorkspaceEntry",
    "WorkspaceOperationError",
    "WorkspacePathError",
    "WorkspaceSearchMatch",
    "WorkspaceSearchResult",
    "WorkspaceWriteResult",
]
