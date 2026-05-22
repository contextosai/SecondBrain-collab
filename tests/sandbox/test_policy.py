"""Tests for sandbox execution isolation policy."""

from __future__ import annotations

from types import SimpleNamespace

from brain.sandbox.policy import ExecutionIsolationPolicy
from brain.sandbox.policy import shell_exec_policy_from_settings
from brain.workflows.executor import SandboxedExecutor


def test_local_policy_denies_write_like_command_without_hard_sandbox(tmp_path):
    policy = ExecutionIsolationPolicy(backend="local", allowed_cwd=tmp_path)

    preflight = policy.command_preflight("touch output.txt", cwd=tmp_path)

    assert preflight.status == "denied"
    assert preflight.write_intent is True
    assert "requires docker or e2b isolation" in preflight.reason


def test_caution_command_requires_approval(tmp_path):
    policy = ExecutionIsolationPolicy(backend="docker", allowed_cwd=tmp_path)

    preflight = policy.command_preflight("rm -f output.txt", cwd=tmp_path)

    assert preflight.status == "approval_required"
    assert preflight.risk.level == "caution"


def test_caution_command_allows_explicit_approval(tmp_path):
    policy = ExecutionIsolationPolicy(backend="docker", allowed_cwd=tmp_path)

    preflight = policy.command_preflight("rm -f output.txt", cwd=tmp_path, approved=True)

    assert preflight.status == "allowed"


def test_dangerous_command_is_denied(tmp_path):
    policy = ExecutionIsolationPolicy(backend="docker", allowed_cwd=tmp_path)

    preflight = policy.command_preflight("rm -rf /", cwd=tmp_path)

    assert preflight.status == "denied"
    assert preflight.risk.should_block is True


def test_working_directory_escape_is_denied(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    policy = ExecutionIsolationPolicy(backend="docker", allowed_cwd=root)

    preflight = policy.command_preflight("ls", cwd=tmp_path)

    assert preflight.status == "denied"
    assert "escapes allowed root" in preflight.reason


def test_write_like_command_must_run_inside_writable_root(tmp_path):
    allowed = tmp_path / "allowed"
    writable = allowed / "writable"
    readonly = allowed / "readonly"
    writable.mkdir(parents=True)
    readonly.mkdir()
    policy = ExecutionIsolationPolicy(
        backend="docker",
        allowed_cwd=allowed,
        writable_roots=(writable,),
    )

    denied = policy.command_preflight("touch output.txt", cwd=readonly)
    allowed_result = policy.command_preflight("touch output.txt", cwd=writable)

    assert denied.status == "denied"
    assert "escapes writable roots" in denied.reason
    assert allowed_result.status == "allowed"


def test_command_allowlist_is_enforced(tmp_path):
    policy = ExecutionIsolationPolicy(
        backend="docker",
        allowed_cwd=tmp_path,
        allowed_commands=("python",),
    )

    preflight = policy.command_preflight("curl http://example.com", cwd=tmp_path)

    assert preflight.status == "denied"
    assert "not in allowlist" in preflight.reason


def test_network_none_blocks_network_executable(tmp_path):
    policy = ExecutionIsolationPolicy(backend="docker", allowed_cwd=tmp_path, network_mode="none")

    preflight = policy.command_preflight("curl http://example.com", cwd=tmp_path)

    assert preflight.status == "denied"
    assert "network isolation policy" in preflight.reason


def test_shell_exec_policy_from_settings_uses_central_preflight(tmp_path):
    settings = SimpleNamespace(
        cwd_root=tmp_path,
        allowlist=["python3"],
        denylist=["curl"],
        isolation_backend="local",
        network_mode="on",
        require_hard_sandbox_for_writes=True,
        allow_unsafe_local=False,
        writable_roots=[],
        timeout_s=5,
        stdout_limit_bytes=111,
        stderr_limit_bytes=222,
    )

    policy = shell_exec_policy_from_settings(settings, no_network=True)
    allowed = policy.command_preflight("python3 -V", cwd=tmp_path)
    denied = policy.command_preflight("curl http://example.com", cwd=tmp_path)

    assert policy.max_output_bytes == 222
    assert allowed.status == "allowed"
    assert denied.status == "denied"


def test_shell_exec_policy_fails_closed_for_write_like_local_command(tmp_path):
    settings = SimpleNamespace(
        cwd_root=tmp_path,
        allowlist=["touch"],
        denylist=[],
        isolation_backend="local",
        network_mode="on",
        require_hard_sandbox_for_writes=True,
        allow_unsafe_local=False,
        writable_roots=[],
        timeout_s=5,
        stdout_limit_bytes=111,
        stderr_limit_bytes=222,
    )

    policy = shell_exec_policy_from_settings(settings)
    preflight = policy.command_preflight("touch output.txt", cwd=tmp_path)

    assert preflight.status == "denied"
    assert "requires docker or e2b isolation" in preflight.reason


def test_shell_exec_policy_allows_explicit_unsafe_local_write(tmp_path):
    settings = SimpleNamespace(
        cwd_root=tmp_path,
        allowlist=["touch"],
        denylist=[],
        isolation_backend="local",
        network_mode="on",
        require_hard_sandbox_for_writes=True,
        allow_unsafe_local=True,
        writable_roots=[],
        timeout_s=5,
        stdout_limit_bytes=111,
        stderr_limit_bytes=222,
    )

    policy = shell_exec_policy_from_settings(settings)
    preflight = policy.command_preflight("touch output.txt", cwd=tmp_path)

    assert preflight.status == "allowed"
    assert preflight.warnings


def test_executable_denylist_does_not_match_substrings(tmp_path):
    policy = ExecutionIsolationPolicy(
        backend="local",
        allowed_cwd=tmp_path,
        allow_unsafe_local=True,
        require_hard_sandbox_for_writes=False,
        allowed_commands=("terraform",),
        denied_commands=("rm",),
    )

    preflight = policy.command_preflight("terraform version", cwd=tmp_path)

    assert preflight.status == "allowed"


def test_sandboxed_executor_uses_injected_policy(tmp_path):
    policy = ExecutionIsolationPolicy(backend="local", allowed_cwd=tmp_path)
    executor = SandboxedExecutor(allowed_cwd=tmp_path, isolation_policy=policy)

    result = executor.execute("touch output.txt", cwd=tmp_path)

    assert result.denied is True
    assert "requires docker or e2b isolation" in result.deny_reason


def test_legacy_compatible_executor_keeps_read_commands_working(tmp_path):
    executor = SandboxedExecutor(allowed_cwd=tmp_path)

    result = executor.execute("echo hello", cwd=tmp_path)

    assert result.returncode == 0
    assert result.denied is False
    assert "hello" in result.stdout
