"""Composite routing for virtual workspace backends."""

from __future__ import annotations

import fnmatch
from pathlib import Path

from brain.runtime.session_env import EnvStat, ExecResult
from brain.runtime.workspace_backend import (
    WorkspaceBackend,
    WorkspaceEditResult,
    WorkspaceEntry,
    WorkspacePathError,
    WorkspaceSearchMatch,
    WorkspaceSearchResult,
    WorkspaceWriteResult,
)


class CompositeWorkspaceBackend:
    """Route virtual workspace roots to concrete backends."""

    def __init__(
        self,
        routes: dict[str, WorkspaceBackend],
        *,
        default_route: str = "workspace",
    ) -> None:
        if not routes:
            raise ValueError("at least one workspace route is required")
        normalized = {name.strip("/"): backend for name, backend in routes.items()}
        if default_route.strip("/") not in normalized:
            raise ValueError(f"default route is not registered: {default_route!r}")
        self._routes = normalized
        self._default_route = default_route.strip("/")

    @property
    def supports_execute(self) -> bool:
        return self._routes[self._default_route].supports_execute

    def stat(self, path: str) -> EnvStat | None:
        backend, rel = self._route(path)
        return backend.stat(rel)

    def list(self, path: str = "", *, glob: str | None = None) -> list[WorkspaceEntry]:
        if self._is_root(path):
            return [
                WorkspaceEntry(name=name, path=f"/{name}", type="directory", size=0)
                for name in sorted(self._routes)
                if not glob or fnmatch.fnmatch(name, glob)
            ]
        backend, rel = self._route(path)
        return backend.list(rel, glob=glob)

    def read_text(self, path: str) -> str:
        backend, rel = self._route(path)
        return backend.read_text(rel)

    def write_text(
        self,
        path: str,
        content: str,
        *,
        mode: str = "overwrite",
    ) -> WorkspaceWriteResult:
        backend, rel = self._route(path)
        return backend.write_text(rel, content, mode=mode)

    def edit_text(
        self,
        path: str,
        *,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
        insert_line: int | None = None,
    ) -> WorkspaceEditResult:
        backend, rel = self._route(path)
        return backend.edit_text(
            rel,
            old_string=old_string,
            new_string=new_string,
            replace_all=replace_all,
            insert_line=insert_line,
        )

    def glob(self, pattern: str, *, path: str = "") -> list[WorkspaceEntry]:
        if self._is_root(path):
            matches: list[WorkspaceEntry] = []
            for backend in self._routes.values():
                matches.extend(backend.glob(pattern))
            return matches
        backend, rel = self._route(path)
        return backend.glob(pattern, path=rel)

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
        if self._is_root(path):
            collected: list[WorkspaceSearchMatch] = []
            files_with_matches = 0
            truncated = False
            limit = max(1, int(max_results))
            for backend in self._routes.values():
                remaining = limit - len(collected)
                if remaining <= 0:
                    truncated = True
                    break
                result = backend.grep(
                    pattern,
                    glob=glob,
                    context_lines=context_lines,
                    max_results=remaining,
                    case_insensitive=case_insensitive,
                )
                collected.extend(result.matches)
                files_with_matches += result.files_with_matches
                truncated = truncated or result.truncated
            return WorkspaceSearchResult(
                pattern=pattern,
                matches=tuple(collected),
                files_with_matches=files_with_matches,
                truncated=truncated,
            )
        backend, rel = self._route(path)
        return backend.grep(
            pattern,
            path=rel,
            glob=glob,
            context_lines=context_lines,
            max_results=max_results,
            case_insensitive=case_insensitive,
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
        backend, rel = self._route(cwd or f"/{self._default_route}")
        return backend.execute(
            argv,
            cwd=rel,
            env=env,
            timeout_s=timeout_s,
            input_text=input_text,
        )

    def resolve_local_path(self, path: str) -> Path | None:
        backend, rel = self._route(path)
        return backend.resolve_local_path(rel)

    def _route(self, path: str) -> tuple[WorkspaceBackend, str]:
        raw = str(path or "").strip().replace("\\", "/")
        if raw in {"", "."}:
            return self._routes[self._default_route], ""
        if raw == "/":
            raise WorkspacePathError("root path must name a workspace route")
        if raw.startswith("/"):
            parts = raw.strip("/").split("/", 1)
            route = parts[0]
            if route not in self._routes:
                known = ", ".join(f"/{name}" for name in sorted(self._routes))
                raise WorkspacePathError(f"unknown workspace root: /{route}; available: {known}")
            rel = parts[1] if len(parts) > 1 else ""
            return self._routes[route], rel
        return self._routes[self._default_route], raw

    @staticmethod
    def _is_root(path: str) -> bool:
        return str(path or "").strip() in {"", ".", "/"}


__all__ = ["CompositeWorkspaceBackend"]
