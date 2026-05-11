"""Tests for virtual workspace agent tools."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from brain.agent.tools import AgentToolRegistry
from brain.agent.toolsets import workspace as workspace_tools
from brain.runtime import CompositeWorkspaceBackend, LocalSessionEnv, SessionWorkspaceBackend


class _FakeRegistry:
    def __init__(
        self, backend: CompositeWorkspaceBackend, repo_root: Path, state_dir: Path
    ) -> None:
        self._workspace_backend = backend
        self.settings = SimpleNamespace(
            shell_exec=SimpleNamespace(cwd_root=repo_root),
            paths=SimpleNamespace(state_dir=state_dir),
        )
        self.tools = {}
        self._write_tools = set()

    def _current_run_context(self):
        return None


def _registry(tmp_path: Path) -> tuple[_FakeRegistry, Path, Path]:
    repo_root = tmp_path / "repo"
    scratch_root = tmp_path / "scratch"
    backend = CompositeWorkspaceBackend(
        {
            "workspace": SessionWorkspaceBackend(
                LocalSessionEnv(repo_root),
                virtual_root="/workspace",
            ),
            "scratch": SessionWorkspaceBackend(
                LocalSessionEnv(scratch_root),
                virtual_root="/scratch",
            ),
        },
        default_route="workspace",
    )
    return _FakeRegistry(backend, repo_root, tmp_path / "state"), repo_root, scratch_root


def test_register_workspace_tools_marks_writes() -> None:
    registry = SimpleNamespace(tools={}, _write_tools=set())

    workspace_tools.register_workspace_tools(registry)

    assert {
        "workspace_list",
        "workspace_read",
        "workspace_write",
        "workspace_edit",
        "workspace_search",
        "workspace_glob",
    }.issubset(registry.tools)
    assert {"workspace_write", "workspace_edit"}.issubset(registry._write_tools)
    assert "workspace" in AgentToolRegistry.AVAILABLE_TOOL_SETS


def test_workspace_tools_round_trip(tmp_path: Path) -> None:
    registry, repo_root, _scratch_root = _registry(tmp_path)

    written = workspace_tools._workspace_write(
        registry,
        {
            "path": "/workspace/docs/example.txt",
            "content": "alpha\nbeta\n",
            "mode": "create",
        },
    )
    assert written["ok"] is True
    assert (repo_root / "docs" / "example.txt").read_text(encoding="utf-8") == "alpha\nbeta\n"

    read = workspace_tools._workspace_read(
        registry,
        {"path": "/workspace/docs/example.txt", "start_line": 1, "end_line": 1},
    )
    assert read["content"].endswith("alpha")
    assert read["line_count"] == 1

    edited = workspace_tools._workspace_edit(
        registry,
        {
            "path": "/workspace/docs/example.txt",
            "old_string": "beta",
            "new_string": "gamma",
        },
    )
    assert edited["replacements"] == 1

    search = workspace_tools._workspace_search(
        registry,
        {"pattern": "gamma", "path": "/workspace", "glob": "**/*.txt"},
    )
    assert search["total_matches"] == 1
    assert search["matches"][0]["path"] == "/workspace/docs/example.txt"

    globbed = workspace_tools._workspace_glob(
        registry,
        {"pattern": "**/*.txt", "path": "/workspace"},
    )
    assert [entry["path"] for entry in globbed["matches"]] == ["/workspace/docs/example.txt"]


def test_workspace_tools_route_scratch_and_resolve_checkpoint_path(tmp_path: Path) -> None:
    registry, _repo_root, scratch_root = _registry(tmp_path)

    out = workspace_tools._workspace_write(
        registry,
        {
            "path": "/scratch/session/note.md",
            "content": "scratch\n",
            "mode": "create",
        },
    )

    assert out["path"] == "/scratch/session/note.md"
    assert (scratch_root / "session" / "note.md").read_text(encoding="utf-8") == "scratch\n"
    assert (
        workspace_tools.resolve_workspace_write_path(
            registry,
            "/scratch/session/note.md",
        )
        == scratch_root / "session" / "note.md"
    )
