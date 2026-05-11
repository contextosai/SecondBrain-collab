"""Tests for SOTA code toolset additions (grep, find_references, find_definition, analyze_dependencies, superpowers)."""  # noqa: E501

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest

from brain.agent.tools import AgentToolRegistry
from brain.background_sessions.file_checkpoints import FileCheckpointManager
from brain.codebase.index import CodebaseIndex
from brain.codebase.models import CodebaseFile, CodebaseSymbol, SymbolKind
from brain.config import get_settings
from brain.kernel import RunContext
from brain.policies import PermissionMode

REPO_ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def py_project(tmp_path: Path) -> Path:
    """Create a small Python project for code tool tests."""
    (tmp_path / "main.py").write_text(
        "from helpers import greet\n"
        "import os\n"
        "\n"
        "def run():\n"
        "    print(greet('world'))\n"
        "\n"
        "class App:\n"
        "    def start(self):\n"
        "        run()\n"
    )
    (tmp_path / "helpers.py").write_text(
        "def greet(name: str) -> str:\n"
        '    return f"Hello, {name}!"\n'
        "\n"
        "def unused_func():\n"
        "    pass\n"
    )
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "__init__.py").write_text("")
    (tmp_path / "sub" / "mod.py").write_text("from helpers import greet\n\nresult = greet('sub')\n")
    return tmp_path


@pytest.fixture
def registry_mock():
    """Minimal mock of AgentToolRegistry with retriever."""
    mock = MagicMock()
    result = MagicMock()
    result.source_path = "vault/test.md"
    result.content = "test content " * 100
    mock.retriever.search.return_value = [result]
    mock.settings = SimpleNamespace(
        shell_exec=SimpleNamespace(cwd_root=REPO_ROOT),
        paths=SimpleNamespace(vault=REPO_ROOT / "vault"),
    )
    mock.permission_mode = PermissionMode.ASK
    return mock


def _make_registry(enabled_tool_sets: list[str]):
    settings = get_settings()
    return AgentToolRegistry(
        settings=settings,
        retriever=Mock(),
        event_log=Mock(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=enabled_tool_sets,
    )


def test_write_file_auto_edit_creates_durable_checkpoint(test_env, monkeypatch) -> None:
    work = test_env["temp_dir"] / "code-write"
    work.mkdir()
    monkeypatch.chdir(work)
    registry = _make_registry(["code"])
    registry.set_permission_mode(PermissionMode.AUTO_EDIT)

    result = registry.run_with_context(
        "write_file",
        {"path": "generated.txt", "content": "hello\n"},
        run_context=RunContext(session_id="sess_code_checkpoint"),
    )

    assert result.status == "ok"
    checkpoint_id = result.telemetry["checkpoint_id"]
    manifest = FileCheckpointManager(
        get_settings().paths.state_dir,
        default_root=work,
    ).get_checkpoint(checkpoint_id)
    assert manifest.entries[0].kind == "missing"
    assert (work / "generated.txt").read_text(encoding="utf-8") == "hello\n"


def _codebase_file(path: str) -> CodebaseFile:
    return CodebaseFile(
        path=path,
        language="python",
        size_bytes=120,
        line_count=12,
        sha256="a" * 64,
        module_dotted=path[:-3].replace("/", "."),
        docstring="Module docs",
        summary="Module summary",
    )


def _codebase_symbol(path: str, qualified_name: str) -> CodebaseSymbol:
    return CodebaseSymbol(
        file_path=path,
        name=qualified_name.rsplit(".", 1)[-1],
        qualified_name=qualified_name,
        kind=SymbolKind.FUNCTION,
        line_start=3,
        line_end=8,
        parent_qualified=None,
        signature=f"{qualified_name}()",
        docstring=None,
        is_public=True,
    )


@dataclass
class FakeBridgeResult:
    ok: bool
    stdout: str
    stderr: str
    returncode: int
    context_chars: int = 0
    last_message: str = ""
    structured_output: dict[str, object] | None = None
    events: list[dict[str, object]] | None = None
    runtime_metadata: dict[str, object] | None = None


# ---------------------------------------------------------------------------
# grep_codebase tests
# ---------------------------------------------------------------------------


class TestGrepCodebase:
    def _call(self, **kwargs):
        from brain.agent.toolsets.code import _grep_codebase

        return _grep_codebase(kwargs)

    def test_basic_pattern(self, py_project: Path):
        result = self._call(pattern="def greet", path=str(py_project))
        assert result["total_matches"] >= 1
        assert any("helpers.py" in m["file"] for m in result["matches"])

    def test_glob_filter(self, py_project: Path):
        result = self._call(pattern="def", path=str(py_project), glob="helpers.py")
        assert result["total_matches"] >= 1
        assert all("helpers" in m["file"] for m in result["matches"])

    def test_case_insensitive(self, py_project: Path):
        result = self._call(pattern="DEF GREET", path=str(py_project), case_insensitive=True)
        assert result["total_matches"] >= 1

    def test_context_lines(self, py_project: Path):
        result = self._call(pattern="def greet", path=str(py_project), context_lines=1)
        match = result["matches"][0]
        # Should have context_before and/or context_after
        assert "context_before" in match
        assert "context_after" in match

    def test_max_results(self, py_project: Path):
        result = self._call(pattern=".", path=str(py_project), max_results=3)
        assert result["total_matches"] <= 3
        assert result["truncated"] is True

    def test_invalid_regex(self, py_project: Path):
        result = self._call(pattern="[invalid", path=str(py_project))
        assert "error" in result

    def test_no_matches(self, py_project: Path):
        result = self._call(pattern="zzz_nonexistent_zzz", path=str(py_project))
        assert result["total_matches"] == 0

    def test_missing_pattern(self):
        result = self._call()
        assert "error" in result


# ---------------------------------------------------------------------------
# find_references tests
# ---------------------------------------------------------------------------


class TestFindReferences:
    def _call(self, **kwargs):
        from brain.agent.toolsets.code import _find_references

        return _find_references(kwargs)

    def test_function_refs(self, py_project: Path):
        result = self._call(symbol="greet", path=str(py_project))
        assert result["count"] >= 3  # definition + 2 imports + calls
        kinds = {r["kind"] for r in result["references"]}
        assert "definition" in kinds or "import" in kinds

    def test_class_ref(self, py_project: Path):
        result = self._call(symbol="App", path=str(py_project))
        assert result["definition"] is not None
        assert result["definition"]["kind"] == "class"

    def test_no_symbol(self):
        result = self._call()
        assert "error" in result

    def test_unknown_symbol(self, py_project: Path):
        result = self._call(symbol="zzz_never_defined", path=str(py_project))
        assert result["count"] == 0


# ---------------------------------------------------------------------------
# find_definition tests
# ---------------------------------------------------------------------------


class TestFindDefinition:
    def _call(self, **kwargs):
        from brain.agent.toolsets.code import _find_definition

        return _find_definition(kwargs)

    def test_function(self, py_project: Path):
        result = self._call(symbol="greet", path=str(py_project))
        assert result["found"] is True
        defn = result["definitions"][0]
        assert defn["kind"] == "function"
        assert "name" in defn["signature"]

    def test_class(self, py_project: Path):
        result = self._call(symbol="App", path=str(py_project))
        assert result["found"] is True
        assert result["definitions"][0]["kind"] == "class"

    def test_method(self, py_project: Path):
        result = self._call(symbol="start", path=str(py_project))
        assert result["found"] is True
        assert result["definitions"][0]["kind"] == "method"

    def test_not_found(self, py_project: Path):
        result = self._call(symbol="nonexistent", path=str(py_project))
        assert result["found"] is False


# ---------------------------------------------------------------------------
# analyze_dependencies tests
# ---------------------------------------------------------------------------


class TestAnalyzeDependencies:
    def _call(self, **kwargs):
        from brain.agent.toolsets.code import _analyze_dependencies

        return _analyze_dependencies(kwargs)

    def test_counts_modules(self, py_project: Path):
        result = self._call(path=str(py_project))
        assert result["modules"] >= 3  # main, helpers, sub/mod

    def test_external_deps(self, py_project: Path):
        result = self._call(path=str(py_project))
        assert "os" in result["external_dependencies"]

    def test_unused_imports(self, py_project: Path):
        result = self._call(path=str(py_project))
        # 'os' is imported but never used in main.py
        unused_files = [u["file"] for u in result["unused_imports"]]
        assert any("main.py" in f for f in unused_files)

    def test_nonexistent_path(self):
        result = self._call(path="/tmp/nonexistent_proj_xyz")
        assert "error" in result


# ---------------------------------------------------------------------------
# codebase tool integration tests
# ---------------------------------------------------------------------------


def test_codebase_status_search_and_working_set_enrichment(test_env):
    settings = get_settings()
    repo_root = test_env["temp_dir"]
    settings.shell_exec.cwd_root = repo_root

    file_path = repo_root / "pkg" / "module.py"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

    with CodebaseIndex(settings.paths.codebase_db_path) as index:
        index.upsert_file(_codebase_file("pkg/module.py"))
        index.replace_symbols(
            "pkg/module.py", [_codebase_symbol("pkg/module.py", "pkg.module.greet")]
        )

    registry = _make_registry(["code"])
    status = registry.run("codebase_status", {})
    assert status["file_count"] == 1
    assert status["symbol_count"] == 1

    search = registry.run("codebase_search", {"query": "greet"})
    assert search["count"] == 1
    assert search["results"][0]["qualified_name"] == "pkg.module.greet"

    run_context = RunContext.create(agent_name="codebase-test")
    read_result = registry.run_with_context(
        "read_file",
        {"path": str(file_path)},
        run_context=run_context,
    )
    assert read_result.status == "ok"
    assert run_context.working_set.file_paths() == ["pkg/module.py"]

    ws_result = registry.run_with_context(
        "codebase_working_set",
        {"markdown": True},
        run_context=run_context,
    ).to_legacy_dict()
    assert ws_result["enriched"]["file_count"] == 1
    assert "`pkg/module.py`" in ws_result["markdown"]


def test_codebase_lsp_symbols_tracks_file_and_symbol(test_env, monkeypatch):
    settings = get_settings()
    repo_root = test_env["temp_dir"]
    settings.shell_exec.cwd_root = repo_root

    file_path = repo_root / "pkg" / "lsp_file.py"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text("def probe():\n    return 1\n", encoding="utf-8")

    registry = _make_registry(["code"])
    run_context = RunContext.create(agent_name="lsp-test")

    fake_symbol = _codebase_symbol("pkg/lsp_file.py", "pkg.lsp_file.probe")
    fake_result = SimpleNamespace(
        ok=True,
        error=None,
        server=SimpleNamespace(name="pyright"),
        symbols=[fake_symbol],
    )
    monkeypatch.setattr("brain.codebase.lsp.probe_file", lambda *args, **kwargs: fake_result)

    result = registry.run_with_context(
        "codebase_lsp_symbols",
        {"file": str(file_path)},
        run_context=run_context,
    ).to_legacy_dict()

    assert result["server"] == "pyright"
    assert result["count"] == 1
    assert run_context.working_set.file_paths() == ["pkg/lsp_file.py"]
    assert run_context.working_set.symbol_names() == ["pkg.lsp_file.probe"]


# ---------------------------------------------------------------------------
# superpower_code_review tests
# ---------------------------------------------------------------------------


class TestSuperpowerCodeReview:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.code import _superpower_code_review

        return _superpower_code_review(registry, kwargs)

    @patch("brain.superpowers.claude_bridge.ClaudeBridge")
    def test_success(self, MockBridge, registry_mock, py_project):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.review.return_value = FakeBridgeResult(
            ok=True, stdout="Looks good!", stderr="", returncode=0, context_chars=100
        )
        result = self._call(registry_mock, path=str(py_project / "main.py"))
        assert result["ok"] is True
        assert result["review"] == "Looks good!"

    @patch("brain.superpowers.claude_bridge.ClaudeBridge")
    def test_success_surfaces_structured_bridge_contract(
        self, MockBridge, registry_mock, py_project
    ):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.review.return_value = FakeBridgeResult(
            ok=True,
            stdout="Updated review\nChanged files: brain/main.py",
            stderr="",
            returncode=0,
            context_chars=18,
            structured_output={
                "status": "success",
                "summary": "Updated review",
                "write_status": "no_op",
                "changed_files": [],
                "notes": ["review only"],
            },
            events=[{"type": "session.started"}, {"type": "session.completed"}],
        )

        result = self._call(registry_mock, path=str(py_project / "main.py"))

        assert result["ok"] is True
        assert result["provider"] == "claude"
        assert result["bridge_contract"] == "claude_v1"
        assert result["write_status"] == "no_op"
        assert result["bridge_event_count"] == 2
        assert result["bridge_event_types"] == ["session.started", "session.completed"]

    @patch("brain.superpowers.claude_bridge.ClaudeBridge")
    def test_unavailable(self, MockBridge, registry_mock, py_project):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = False
        result = self._call(registry_mock, path=str(py_project / "main.py"))
        assert result["failure_reason"] == "bridge_unavailable"
        assert result["fallback_recommended"] is True
        assert result["fallback_tool_family"] == "internal_code_tools"

    def test_missing_path(self, registry_mock):
        result = self._call(registry_mock)
        assert "error" in result

    def test_nonexistent_path(self, registry_mock):
        result = self._call(registry_mock, path="/tmp/zzz_no_such_file")
        assert "error" in result


# ---------------------------------------------------------------------------
# superpower_refactor tests
# ---------------------------------------------------------------------------


class TestSuperpowerRefactor:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.code import _superpower_refactor

        return _superpower_refactor(registry, kwargs)

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_success(self, MockBridge, registry_mock, py_project):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=True, stdout="Refactored!", stderr="", returncode=0, context_chars=50
        )
        result = self._call(
            registry_mock,
            path=str(py_project / "main.py"),
            instruction="extract run() into a separate module",
        )
        assert result["ok"] is True
        assert result["provider"] == "codex"

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_unavailable(self, MockBridge, registry_mock, py_project):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = False
        result = self._call(registry_mock, path=str(py_project / "main.py"), instruction="refactor")
        assert result["failure_reason"] == "bridge_unavailable"
        assert result["fallback_recommended"] is True
        assert result["fallback_tool_family"] == "internal_code_tools"

    def test_missing_instruction(self, registry_mock, py_project):
        result = self._call(registry_mock, path=str(py_project / "main.py"))
        assert "error" in result


# ---------------------------------------------------------------------------
# superpower_generate tests
# ---------------------------------------------------------------------------


class TestSuperpowerGenerate:
    def _call(self, registry, **kwargs):
        from brain.agent.toolsets.code import _superpower_generate

        return _superpower_generate(registry, kwargs)

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_success(self, MockBridge, registry_mock):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=True, stdout="def hello(): pass", stderr="", returncode=0, context_chars=0
        )
        result = self._call(registry_mock, task="Write a hello function")
        assert result["ok"] is True
        assert "hello" in result["output"]
        _, kwargs = bridge_inst.run.call_args
        assert kwargs["cwd"] == REPO_ROOT
        assert REPO_ROOT in kwargs["add_dirs"]
        assert kwargs["approval_mode"] == "suggest"

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_write_output(self, MockBridge, registry_mock, tmp_path):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=True, stdout="# generated", stderr="", returncode=0
        )
        out = tmp_path / "gen.py"
        result = self._call(registry_mock, task="Generate code", output_path=str(out))
        assert result["ok"] is True
        assert result["written_to"] == str(out)
        assert out.read_text() == "# generated"

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_unavailable(self, MockBridge, registry_mock):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = False
        result = self._call(registry_mock, task="Generate code")
        assert result["failure_reason"] == "bridge_unavailable"
        assert result["fallback_recommended"] is True
        assert result["fallback_tool_family"] == "internal_code_tools"

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_timeout_sets_structured_fallback_fields(self, MockBridge, registry_mock):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=False,
            stdout="",
            stderr="claude timed out after 20s",
            returncode=1,
            context_chars=25,
        )
        result = self._call(registry_mock, task="Generate code")
        assert result["failure_reason"] == "bridge_timeout"
        assert result["fallback_recommended"] is True
        assert result["fallback_tool_family"] == "internal_code_tools"
        assert result["context_chars"] == 25

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_auth_failure_sets_bridge_auth_required(self, MockBridge, registry_mock):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=False,
            stdout="",
            stderr="Not logged in · Please run /login",
            returncode=1,
            context_chars=10,
            runtime_metadata={"assistant_error": "authentication_failed"},
        )
        result = self._call(registry_mock, task="Generate code")
        assert result["failure_reason"] == "bridge_auth_required"
        assert result["fallback_recommended"] is True

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_rate_limit_failure_sets_bridge_rate_limited(self, MockBridge, registry_mock):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=False,
            stdout="",
            stderr="You've hit your limit · resets 4:30pm (Asia/Calcutta)",
            returncode=1,
            context_chars=10,
            runtime_metadata={"assistant_error": "rate_limit", "api_error_status": 429},
        )
        result = self._call(registry_mock, task="Generate code")
        assert result["failure_reason"] == "bridge_rate_limited"
        assert result["bridge_runtime_metadata"]["assistant_error"] == "rate_limit"

    @patch("brain.superpowers.claude_bridge.ClaudeBridge")
    def test_claude_generate_maps_auto_edit_permission_mode(self, MockBridge, registry_mock):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=True, stdout="done", stderr="", returncode=0, context_chars=0
        )
        registry_mock.permission_mode = PermissionMode.AUTO_EDIT

        self._call(registry_mock, task="Generate code", provider="claude")

        _, kwargs = bridge_inst.run.call_args
        assert kwargs["permission_mode"] == "acceptEdits"

    @patch("brain.superpowers.claude_bridge.ClaudeBridge")
    def test_claude_generate_surfaces_structured_bridge_contract(self, MockBridge, registry_mock):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=True,
            stdout="Created helper\nChanged files: brain/helper.py",
            stderr="",
            returncode=0,
            context_chars=12,
            structured_output={
                "status": "success",
                "summary": "Created helper",
                "write_status": "succeeded",
                "changed_files": ["brain/helper.py"],
                "notes": ["done"],
            },
            events=[{"type": "session.started"}, {"type": "session.completed"}],
            runtime_metadata={"model": "claude-opus-4-7", "permission_mode": "default"},
        )

        result = self._call(registry_mock, task="Add helper", provider="claude")

        assert result["ok"] is True
        assert result["provider"] == "claude"
        assert result["bridge_contract"] == "claude_v1"
        assert result["write_status"] == "succeeded"
        assert result["changed_files"] == ["brain/helper.py"]
        assert result["bridge_event_count"] == 2
        assert result["bridge_event_types"] == ["session.started", "session.completed"]
        assert result["bridge_runtime_metadata"]["model"] == "claude-opus-4-7"

    @patch("brain.superpowers.codex_bridge.CodexBridge")
    def test_codex_generate_surfaces_structured_bridge_contract(self, MockBridge, registry_mock):
        bridge_inst = MockBridge.return_value
        bridge_inst.available.return_value = True
        bridge_inst.run.return_value = FakeBridgeResult(
            ok=True,
            stdout="Updated tests\nChanged files: tests/test_demo.py",
            stderr="",
            returncode=0,
            context_chars=12,
            structured_output={
                "status": "success",
                "summary": "Updated tests",
                "write_status": "succeeded",
                "changed_files": ["tests/test_demo.py"],
                "notes": ["done"],
            },
            events=[{"type": "turn.started"}, {"type": "turn.completed"}],
        )

        result = self._call(
            registry_mock,
            task="Add a regression test",
            provider="codex",
            approval_mode="auto-edit",
        )

        assert result["ok"] is True
        assert result["provider"] == "codex"
        assert result["bridge_contract"] == "codex_v1"
        assert result["write_status"] == "succeeded"
        assert result["changed_files"] == ["tests/test_demo.py"]
        assert result["bridge_event_count"] == 2
        assert result["bridge_event_types"] == ["turn.started", "turn.completed"]

    def test_missing_task(self, registry_mock):
        result = self._call(registry_mock)
        assert "error" in result
