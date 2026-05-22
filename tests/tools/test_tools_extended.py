"""Tests for the extended browser/http/sandbox/connector/analytics/eval/extract/mcp tool sets."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from brain.agent.tools import AgentToolRegistry
from brain.agent.toolsets.browser import (
    _browser_allowed_domains,
    _confirmation_errors,
    _domain_error,
    _redact_browser_value,
)
from brain.cli import app
from brain.config import get_settings
from brain.mcp.models import AuthMeta, CanonicalCapability, CapabilityKind, CostMeta, SafetyMeta
from brain.runtime.auth_http import AuthProfile, AuthProfileStore
from brain.sandbox.models import SandboxResult
from brain.sandbox.router import SandboxUnavailableError

pytestmark = [pytest.mark.integration]


runner = CliRunner()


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


def test_tool_sets_command_lists_extended_sets(test_env):
    _ = test_env
    result = runner.invoke(app, ["tool-sets", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    for name in ("browser", "http", "sandbox", "connectors", "analytics", "eval", "extract", "mcp"):
        assert name in payload["available_tool_sets"]


def test_auth_profile_store_roundtrip(tmp_path):
    store = AuthProfileStore(tmp_path / "auth_profiles.json")
    store.upsert_profile(
        AuthProfile(
            name="github",
            base_url="https://api.github.com",
            token_env="GITHUB_TOKEN",
            headers={"Accept": "application/json"},
        )
    )
    profile = store.get_profile("github")
    assert profile is not None
    assert profile.base_url == "https://api.github.com"
    assert store.delete_profile("github") is True
    assert store.get_profile("github") is None


def test_connectors_auth_set_and_list_cli(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "connectors",
            "auth-set",
            "github",
            "--base-url",
            "https://api.github.com",
            "--provider",
            "github",
            "--token-env",
            "GITHUB_TOKEN",
            "--header",
            "Accept=application/json",
        ],
    )
    assert result.exit_code == 0
    result = runner.invoke(app, ["connectors", "auth-list", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert any(item["name"] == "github" for item in payload["profiles"])


def test_connectors_auth_show_test_and_delete_cli(test_env):
    _ = test_env
    runner.invoke(
        app,
        [
            "connectors",
            "auth-set",
            "jira",
            "--base-url",
            "https://jira.example.com",
            "--provider",
            "jira",
        ],
    )
    show = runner.invoke(app, ["connectors", "auth-show", "jira", "--json"])
    assert show.exit_code == 0
    assert json.loads(show.stdout)["base_url"] == "https://jira.example.com"

    with patch(
        "brain.cli.connectors.http_request",
        return_value={"status_code": 200, "url": "https://jira.example.com/rest/api/3/project"},
    ):
        test = runner.invoke(
            app, ["connectors", "auth-test", "jira", "/rest/api/3/project", "--json"]
        )
    assert test.exit_code == 0
    assert json.loads(test.stdout)["status_code"] == 200

    delete = runner.invoke(app, ["connectors", "auth-delete", "jira"])
    assert delete.exit_code == 0


def test_http_profile_request_uses_saved_profile(test_env):
    _ = test_env
    settings = get_settings()
    AuthProfileStore(settings.paths.state_dir / "auth_profiles.json").upsert_profile(
        AuthProfile(name="github", base_url="https://api.github.com", token_env="GITHUB_TOKEN")
    )
    registry = _make_registry(["http"])
    with patch(
        "brain.agent.toolsets.http.http_request", return_value={"status_code": 200}
    ) as mock_request:
        result = registry.run(
            "http_profile_request",
            {"profile": "github", "path": "/repos/acme/demo/issues"},
            confirm_write=True,
        )
    assert result["status_code"] == 200
    assert mock_request.call_args.kwargs["profile"].base_url == "https://api.github.com"


def test_http_profile_request_get_is_not_write_gated(test_env):
    _ = test_env
    settings = get_settings()
    AuthProfileStore(settings.paths.state_dir / "auth_profiles.json").upsert_profile(
        AuthProfile(name="svc", base_url="https://api.example.com")
    )
    registry = _make_registry(["http"])
    with patch("brain.agent.toolsets.http.http_request", return_value={"status_code": 200}):
        result = registry.run(
            "http_profile_request",
            {"profile": "svc", "path": "/health", "method": "GET"},
        )
    assert result["status_code"] == 200


def test_http_profile_request_post_requires_confirmation(test_env):
    _ = test_env
    settings = get_settings()
    AuthProfileStore(settings.paths.state_dir / "auth_profiles.json").upsert_profile(
        AuthProfile(name="svc", base_url="https://api.example.com")
    )
    registry = _make_registry(["http"])
    result = registry.run(
        "http_profile_request",
        {"profile": "svc", "path": "/mutate", "method": "POST"},
    )
    assert "Write confirmation required" in str(result.get("error", ""))


def test_openapi_invoke_get_is_not_write_gated(test_env, tmp_path):
    _ = test_env
    spec = tmp_path / "openapi.yaml"
    spec.write_text(
        "\n".join(
            [
                "openapi: 3.0.0",
                "servers:",
                "  - url: https://api.example.com",
                "paths:",
                "  /health:",
                "    get:",
                "      operationId: getHealth",
            ]
        ),
        encoding="utf-8",
    )
    registry = _make_registry(["http"])
    with patch("brain.agent.toolsets.http.http_request", return_value={"status_code": 200}):
        result = registry.run(
            "openapi_invoke",
            {"spec_path": str(spec), "operation_id": "getHealth"},
        )
    assert result["status_code"] == 200


def test_sandbox_run_code_captures_artifact(test_env, monkeypatch):
    _ = test_env
    settings = get_settings()
    monkeypatch.setattr(settings.sandbox, "backend", "local")
    registry = _make_registry(["sandbox"])
    result = registry.run(
        "sandbox_run_code",
        {
            "language": "python",
            "code": "from pathlib import Path\nPath('artifact.txt').write_text('ok', encoding='utf-8')\nprint('done')\n",  # noqa: E501
            "artifact_paths": ["artifact.txt"],
        },
        confirm_write=True,
    )
    assert result["returncode"] == 0
    assert "done" in result["stdout"]
    assert any(path.endswith("artifact.txt") for path in result["artifacts"])
    assert result["sandbox_backend"] == "local"


def test_sandbox_run_code_uses_configured_docker_backend(test_env, monkeypatch):
    _ = test_env
    settings = get_settings()
    monkeypatch.setattr(settings.sandbox, "backend", "docker")
    monkeypatch.setattr(settings.sandbox, "fail_if_unavailable", True)

    class FakeDockerSandbox:
        def run_script(self, *, command, working_dir):  # noqa: ANN001
            assert command == ["python", "main.py"]
            (working_dir / "artifact.txt").write_text("ok", encoding="utf-8")
            return SandboxResult(stdout="done\n", stderr="", exit_code=0, backend="docker")

    monkeypatch.setattr("brain.agent.toolsets.sandbox.DockerSandbox", FakeDockerSandbox)
    monkeypatch.setattr(
        "brain.agent.toolsets.sandbox.get_sandbox",
        lambda *args, **kwargs: FakeDockerSandbox(),
    )

    registry = _make_registry(["sandbox"])
    result = registry.run(
        "sandbox_run_code",
        {
            "language": "python",
            "code": "print('done')",
            "artifact_paths": ["artifact.txt"],
        },
        confirm_write=True,
    )

    assert result["returncode"] == 0
    assert result["sandbox_backend"] == "docker"
    assert any(path.endswith("artifact.txt") for path in result["artifacts"])


def test_sandbox_run_code_fails_closed_when_hard_sandbox_unavailable(test_env, monkeypatch):
    _ = test_env
    settings = get_settings()
    monkeypatch.setattr(settings.sandbox, "backend", "docker")
    monkeypatch.setattr(settings.sandbox, "fail_if_unavailable", True)

    def fail_get_sandbox(*args, **kwargs):  # noqa: ANN001
        raise SandboxUnavailableError("Docker backend requested but Docker daemon is not reachable")

    monkeypatch.setattr("brain.agent.toolsets.sandbox.get_sandbox", fail_get_sandbox)

    registry = _make_registry(["sandbox"])
    result = registry.run(
        "sandbox_run_code",
        {"language": "python", "code": "print('should not run')"},
        confirm_write=True,
    )

    assert result["returncode"] == -1
    assert result["denied"] is True
    assert result["sandbox_backend"] == "docker"
    assert "not reachable" in result["stderr"]


def test_connector_tool_calls_profiled_http(test_env):
    _ = test_env
    settings = get_settings()
    AuthProfileStore(settings.paths.state_dir / "auth_profiles.json").upsert_profile(
        AuthProfile(name="gh", base_url="https://api.github.com")
    )
    registry = _make_registry(["connectors"])
    with patch(
        "brain.agent.toolsets.connectors_ext.http_request",
        return_value={"status_code": 200, "json": [{"number": 1}]},
    ) as mock_request:
        result = registry.run(
            "github_list_pull_requests",
            {"profile": "gh", "repo": "acme/demo"},
        )
    assert result["status_code"] == 200
    assert mock_request.call_args.kwargs["path_or_url"] == "/repos/acme/demo/pulls"


def test_workflow_run_shell_delegates_to_platform_tools(test_env):
    _ = test_env
    registry = _make_registry(["workflow"])
    with patch.object(
        registry._platform_tools,
        "shell_exec",
        return_value=SimpleNamespace(
            model_dump=lambda mode="json": {
                "command": ["python", "-m", "pytest"],
                "cwd": str(registry.settings.shell_exec.cwd_root),
                "exit_code": 0,
                "stdout": "ok",
                "stderr": "",
                "truncated": False,
                "duration_ms": 12,
                "dry_run": False,
                "blocked": False,
                "file_writes": 0,
            }
        ),
    ) as mock_shell:
        result = registry.run(
            "run_shell",
            {"command": "python -m pytest", "cwd": ".", "timeout_s": 5},
            confirm_write=True,
        )
    assert result["exit_code"] == 0
    request = mock_shell.call_args.args[0]
    assert request.command == "python -m pytest"
    assert request.cwd == "."
    assert request.timeout_s == 5


def test_workflow_schedule_task_delegates_to_platform_task_store(test_env):
    _ = test_env
    registry = _make_registry(["workflow"])
    with patch.object(
        registry._platform_tools,
        "task_create",
        return_value={
            "task_id": "task_123",
            "task": {
                "task_id": "task_123",
                "title": "Follow up",
                "status": "open",
                "due_at": "2026-03-08T00:00:00+00:00",
                "metadata": {"project_id": "proj_1", "recurrence": "weekly"},
            },
        },
    ) as mock_task_create:
        result = registry.run(
            "schedule_task",
            {
                "title": "Follow up",
                "description": "Ping the team",
                "due_date": "+1d",
                "recurrence": "weekly",
                "project_id": "proj_1",
            },
            confirm_write=True,
        )
    assert result["task_id"] == "task_123"
    assert result["status"] == "open"
    request = mock_task_create.call_args.args[0]
    assert request.title == "Follow up"
    assert request.source == "workflow.schedule_task"
    assert request.metadata == {"project_id": "proj_1", "recurrence": "weekly"}


def test_extract_table_data_from_html(test_env, tmp_path):
    _ = test_env
    registry = _make_registry(["extract"])
    html = tmp_path / "table.html"
    html.write_text(
        "<html><body><table><tr><th>Name</th><th>Count</th></tr><tr><td>A</td><td>2</td></tr></table></body></html>",
        encoding="utf-8",
    )
    result = registry.run("extract_table_data", {"path": str(html)})
    assert result["columns"] == ["Name", "Count"]
    assert result["rows"] == [["A", "2"]]


def test_eval_regression_suite_writes_report(test_env):
    _ = test_env
    registry = _make_registry(["eval"])
    result = registry.run(
        "eval_regression_suite",
        {
            "suite_name": "demo_suite",
            "cases": [
                {
                    "name": "c1",
                    "actual": "answer with source",
                    "expected_contains": ["source"],
                    "latency_ms": 42,
                },
                {"name": "c2", "actual": "all good", "expected_regex": "good", "latency_ms": 10},
            ],
        },
    )
    assert result["passed"] == 2
    assert Path(result["artifacts"][0]).exists()


def test_browser_run_flow_can_proxy_to_mcp(test_env):
    _ = test_env
    registry = _make_registry(["browser"])
    fake_host = SimpleNamespace(
        call_tool=lambda **kwargs: SimpleNamespace(
            ok=True, output={"session_id": "mcp-1", "url": "https://example.com"}
        )
    )
    with patch("brain.mcp.client.build_mcp_host", return_value=fake_host):
        result = registry.run(
            "browser_run_flow",
            {"start_url": "https://example.com", "steps": [], "mcp_server": "browser"},
            confirm_write=True,
        )
    assert result["session_id"] == "mcp-1"


def test_browser_loop_policy_blocks_unlisted_domains_and_requires_confirmation():
    allowed = _browser_allowed_domains("https://app.example.com/start", None)

    assert allowed == ("app.example.com",)
    assert _domain_error("https://app.example.com/next", allowed) == ""
    assert "blocked outside allowed domains" in _domain_error("https://evil.example.net", allowed)
    assert _confirmation_errors(
        [{"action": "click", "selector": "button.delete-account"}],
        risky_confirmed=False,
    ) == [{"step": 1, "action": "click", "selector": "button.delete-account"}]
    assert _redact_browser_value("input[name=password]", "secret") == "[REDACTED]"


def test_mcp_list_tools_exposes_allowed_tools_and_annotations(test_env, monkeypatch):
    _ = test_env
    settings = get_settings()
    monkeypatch.setattr(
        settings.control_plane,
        "mcp_servers",
        [
            {
                "name": "demo",
                "protocol": "mcp",
                "protocol_version": "2025-11-25",
                "transport": "stdio",
                "command": "demo",
                "enabled": True,
                "allowed_tools": ["list_*", "delete_*"],
                "require_approval": ["delete_*"],
            }
        ],
    )
    registry = _make_registry(["mcp"])
    fake_caps = [
        CanonicalCapability(
            provider="demo",
            name="list_notes",
            kind=CapabilityKind.TOOL,
            title="List Notes",
            description="List records",
            input_schema={"type": "object", "properties": {}},
            safety=SafetyMeta(read_only=True, requires_confirmation=False),
            auth=AuthMeta(),
            cost=CostMeta(),
        ),
        CanonicalCapability(
            provider="demo",
            name="delete_note",
            kind=CapabilityKind.TOOL,
            title="Delete Note",
            description="Delete a record",
            input_schema={"type": "object", "properties": {"id": {"type": "string"}}},
            safety=SafetyMeta(read_only=False, requires_confirmation=True),
            auth=AuthMeta(),
            cost=CostMeta(cost_class="external_write"),
        ),
    ]
    monkeypatch.setattr(
        "brain.agent.toolsets.mcp.MCPService.expose_capabilities",
        lambda self, **kwargs: type(
            "_Exposure", (), {"selected": tuple(fake_caps), "excluded": ()}
        )(),
    )
    monkeypatch.setattr(
        "brain.agent.toolsets.mcp.MCPExecutor.call_tool",
        lambda self, server, tool_name, arguments: {"ok": True, "args": arguments},
    )

    result = registry.run("mcp_list_tools", {})
    names = {(tool["provider"], tool["name"]) for tool in result["tools"]}
    assert ("demo", "list_notes") in names
    assert ("demo", "delete_note") in names
    readonly = next(tool for tool in result["tools"] if tool["name"] == "list_notes")
    destructive = next(tool for tool in result["tools"] if tool["name"] == "delete_note")
    assert readonly["safety"]["read_only"] is True
    assert destructive["safety"]["requires_confirmation"] is True

    read_result = registry.run(
        "mcp_call_tool",
        {"server": "demo", "tool": "list_notes", "arguments": {}},
    )
    assert read_result["ok"] is True

    blocked = registry.run(
        "mcp_call_tool",
        {"server": "demo", "tool": "delete_note", "arguments": {"id": "1"}},
    )
    assert "Write confirmation required" in str(blocked.get("error", ""))


def test_mcp_call_tool_rejects_disallowed_tools(test_env, monkeypatch):
    _ = test_env
    settings = get_settings()
    monkeypatch.setattr(
        settings.control_plane,
        "mcp_servers",
        [
            {
                "name": "demo",
                "protocol": "mcp",
                "protocol_version": "2025-11-25",
                "transport": "stdio",
                "command": "demo",
                "enabled": True,
                "allowed_tools": ["list_*"],
            }
        ],
    )
    registry = _make_registry(["mcp"])

    result = registry.run(
        "mcp_call_tool",
        {"server": "demo", "tool": "delete_note", "arguments": {"id": "1"}},
        confirm_write=True,
    )
    assert "not allowed" in str(result.get("error", ""))


def test_duckdb_query_works_with_fake_driver(test_env, tmp_path, monkeypatch):
    _ = test_env
    registry = _make_registry(["analytics"])
    sqlite_path = tmp_path / "demo.db"
    import sqlite3

    with sqlite3.connect(sqlite_path) as conn:
        conn.execute("CREATE TABLE events (name TEXT, count INTEGER)")
        conn.execute("INSERT INTO events VALUES ('alpha', 2)")

    class FakeConn:
        def __init__(self):
            self.description = [("name",), ("count",)]

        def execute(self, sql, params=None):
            _ = params
            if "SELECT" in sql.upper():
                return self
            return self

        def executemany(self, sql, rows):
            _ = (sql, rows)

        def fetchall(self):
            return [("alpha", 2)]

        def close(self):
            return None

    fake_duckdb = SimpleNamespace(connect=lambda _: FakeConn())
    monkeypatch.setitem(sys.modules, "duckdb", fake_duckdb)

    result = registry.run(
        "duckdb_query",
        {
            "sql": "SELECT * FROM events",
            "sources": {"events": f"sqlite:{sqlite_path}#events"},
        },
    )
    assert result["columns"] == ["name", "count"]
    assert result["rows"] == [["alpha", 2]]
