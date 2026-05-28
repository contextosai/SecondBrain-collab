"""Tests for :mod:`brain.kernel.sandbox` (Wave 4C).

Covers the Sandbox ABC, the four concrete impls, the
:class:`SandboxablePreference` enum, the value-type factories
(:class:`SandboxProfile` / :class:`FileSystemPolicy` /
:class:`ResourceLimits`), and the :func:`get_platform_sandbox` dispatch.

Local-host contract:
    * ``NoSandbox`` runs unconditionally.
    * ``MacosSeatbeltSandbox`` is exercised end-to-end on Darwin only
      (gated with ``pytest.mark.skipif``).
    * ``LinuxLandlockSandbox`` / ``WindowsJobObjectSandbox`` are
      verified to report ``is_available() == False`` off-platform and
      to raise :class:`SandboxUnavailable` from ``REQUIRE``.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from operator import add as op_add
from pathlib import Path

import pytest

from brain.kernel.sandbox import (
    FileSystemPolicy,
    LinuxLandlockSandbox,
    MacosSeatbeltSandbox,
    NetworkPolicy,
    NoSandbox,
    ResourceLimits,
    Sandbox,
    SandboxProfile,
    SandboxResult,
    SandboxType,
    SandboxUnavailable,
    SandboxablePreference,
    WindowsJobObjectSandbox,
    _build_seatbelt_profile,
    get_platform_sandbox,
)


# ---------------------------------------------------------------------------
# Module-level helpers — must be importable so ``execute_callable`` can
# pickle them. Locally-defined test helpers can't be unpickled.
# ---------------------------------------------------------------------------


def _identity(x):
    return x


def _double(x):
    return x * 2


def _sleep_then_return(seconds, value):
    time.sleep(seconds)
    return value


def _write_outside(path):
    with open(path, "w") as fh:
        fh.write("escaped")
    return "wrote"


def _raise_value_error(msg):
    raise ValueError(msg)


# ---------------------------------------------------------------------------
# SandboxType enum
# ---------------------------------------------------------------------------


def test_sandbox_type_membership_covers_all_platforms():
    assert {t.value for t in SandboxType} == {
        "none",
        "macos_seatbelt",
        "linux_landlock",
        "windows_job_object",
    }


def test_sandbox_preference_membership():
    assert {p.value for p in SandboxablePreference} == {"auto", "require", "forbid"}


# ---------------------------------------------------------------------------
# Value-type factories
# ---------------------------------------------------------------------------


def test_filesystem_policy_defaults_are_empty():
    fs = FileSystemPolicy()
    assert fs.allowed_paths == ()
    assert fs.read_only_paths == ()
    assert fs.denied_paths == ()


def test_filesystem_policy_workspace_default(tmp_path):
    fs = FileSystemPolicy.workspace_default(tmp_path)
    assert tmp_path.resolve() in fs.allowed_paths
    # Read-only carve-outs cover system locations.
    ro_paths = {str(p) for p in fs.read_only_paths}
    assert "/etc" in ro_paths
    assert "/usr" in ro_paths
    # Home is denied so .ssh and shell history are off-limits.
    home = Path(os.path.expanduser("~")).resolve()
    assert home in fs.denied_paths


def test_network_policy_defaults_deny_everything():
    n = NetworkPolicy()
    assert n.allow_localhost is False
    assert n.allowed_hosts == ()
    assert n.denied_hosts == ()


def test_resource_limits_defaults_are_none():
    rl = ResourceLimits()
    assert rl.cpu_seconds is None
    assert rl.memory_mb is None
    assert rl.file_size_mb is None
    assert rl.open_files is None
    assert rl.wall_clock_s is None


def test_sandbox_profile_workspace_write_factory(tmp_path):
    prof = SandboxProfile.workspace_write(tmp_path)
    assert prof.name == "workspace_write"
    assert tmp_path.resolve() in prof.filesystem.allowed_paths
    assert prof.network.allow_localhost is False
    assert prof.limits.wall_clock_s == 120.0


def test_sandbox_profile_read_only_factory_blocks_writes():
    prof = SandboxProfile.read_only()
    assert prof.name == "read_only"
    assert prof.filesystem.allowed_paths == ()
    assert Path("/") in prof.filesystem.read_only_paths


def test_sandbox_profile_network_read_factory_allows_network():
    prof = SandboxProfile.network_read()
    assert prof.name == "network_read"
    assert prof.network.allow_localhost is True
    assert "*" in prof.network.allowed_hosts


def test_sandbox_profile_frozen():
    """SandboxProfile is a frozen dataclass — mutation raises."""
    prof = SandboxProfile.read_only()
    with pytest.raises(Exception):
        prof.name = "mutated"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Sandbox is an ABC
# ---------------------------------------------------------------------------


def test_sandbox_abc_cannot_be_instantiated():
    with pytest.raises(TypeError):
        Sandbox()  # type: ignore[abstract]


# ---------------------------------------------------------------------------
# NoSandbox — always available
# ---------------------------------------------------------------------------


def test_no_sandbox_is_always_available():
    sbx = NoSandbox()
    assert sbx.type is SandboxType.NONE
    assert sbx.is_available() is True


def test_no_sandbox_execute_command_returns_stdout():
    sbx = NoSandbox()

    async def go():
        return await sbx.execute_command(
            ["echo", "hello-from-nosandbox"],
            profile=SandboxProfile.read_only(),
        )

    result = asyncio.run(go())
    assert result.success is True
    assert "hello-from-nosandbox" in result.stdout
    assert result.exit_code == 0
    assert result.timed_out is False


def test_no_sandbox_execute_command_redacts_secrets():
    """Stdout is run through SecretRedactor — Anthropic keys masked."""
    sbx = NoSandbox()

    async def go():
        return await sbx.execute_command(
            ["echo", "key=sk-ant-abcdefghijklmnopqrstuvwx"],
            profile=SandboxProfile.read_only(),
        )

    result = asyncio.run(go())
    assert result.success is True
    assert "sk-ant-abcdefghij" not in result.stdout
    assert "[REDACTED:anthropic_key]" in result.stdout


def test_no_sandbox_execute_command_captures_nonzero_exit():
    sbx = NoSandbox()

    async def go():
        return await sbx.execute_command(
            [sys.executable, "-c", "import sys; sys.exit(2)"],
            profile=SandboxProfile.read_only(),
        )

    result = asyncio.run(go())
    assert result.success is False
    assert result.exit_code == 2


def test_no_sandbox_execute_callable_sync_returns_value():
    sbx = NoSandbox()

    async def go():
        return await sbx.execute_callable(
            op_add,
            args=(2, 3),
            profile=SandboxProfile.read_only(),
        )

    result = asyncio.run(go())
    assert result.success is True
    assert result.return_value == 5
    assert result.exit_code == 0


def test_no_sandbox_execute_callable_async_returns_value():
    async def aio_double(x):
        await asyncio.sleep(0)
        return x * 2

    sbx = NoSandbox()

    async def go():
        return await sbx.execute_callable(aio_double, args=(7,), profile=SandboxProfile.read_only())

    result = asyncio.run(go())
    assert result.success is True
    assert result.return_value == 14


def test_no_sandbox_execute_callable_surfaces_exception():
    sbx = NoSandbox()

    async def go():
        return await sbx.execute_callable(
            _raise_value_error, args=("boom",), profile=SandboxProfile.read_only()
        )

    result = asyncio.run(go())
    assert result.success is False
    assert "ValueError" in result.stderr
    assert "boom" in result.stderr


def test_no_sandbox_wall_clock_times_out_a_sleep():
    """ResourceLimits.wall_clock_s is enforced via asyncio.wait_for."""
    sbx = NoSandbox()
    profile = SandboxProfile(
        filesystem=FileSystemPolicy(),
        network=NetworkPolicy(),
        limits=ResourceLimits(wall_clock_s=0.1),
    )

    async def go():
        return await sbx.execute_callable(_sleep_then_return, args=(2.0, "ok"), profile=profile)

    result = asyncio.run(go())
    assert result.success is False
    assert result.timed_out is True


# ---------------------------------------------------------------------------
# macOS Seatbelt — requires Darwin
# ---------------------------------------------------------------------------


_DARWIN_ONLY = pytest.mark.skipif(sys.platform != "darwin", reason="macOS-only sandbox")


def test_seatbelt_is_available_off_darwin_returns_false():
    """On non-darwin hosts, is_available must be False even though the class exists."""
    sbx = MacosSeatbeltSandbox()
    assert sbx.type is SandboxType.MACOS_SEATBELT
    if sys.platform != "darwin":
        assert sbx.is_available() is False


@_DARWIN_ONLY
def test_seatbelt_is_available_on_darwin():
    assert MacosSeatbeltSandbox().is_available() is True


def test_seatbelt_profile_text_has_required_directives(tmp_path):
    """_build_seatbelt_profile renders the documented Scheme syntax."""
    profile = SandboxProfile.workspace_write(tmp_path)
    text = _build_seatbelt_profile(profile)
    assert text.startswith("(version 1)")
    assert "(deny default)" in text
    assert "(allow process-exec*)" in text
    assert "(allow file-read*" in text
    # Workspace path appears as a write-allow subpath.
    assert str(tmp_path.resolve()) in text


def test_seatbelt_profile_read_only_denies_network():
    text = _build_seatbelt_profile(SandboxProfile.read_only())
    assert "(deny network*)" in text


def test_seatbelt_profile_network_read_allows_network():
    text = _build_seatbelt_profile(SandboxProfile.network_read())
    assert "(allow network*)" in text


@_DARWIN_ONLY
def test_seatbelt_execute_command_runs_simple_binary():
    sbx = MacosSeatbeltSandbox()

    async def go():
        return await sbx.execute_command(
            ["/bin/echo", "via-seatbelt"],
            profile=SandboxProfile.read_only(),
        )

    result = asyncio.run(go())
    assert result.success is True
    assert "via-seatbelt" in result.stdout


@_DARWIN_ONLY
def test_seatbelt_blocks_write_outside_allowed_paths(tmp_path):
    """A write outside ``allowed_paths`` should be blocked by Seatbelt."""
    sbx = MacosSeatbeltSandbox()
    # Profile allows tmp_path/scratch only — try to write to tmp_path itself.
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    forbidden = tmp_path / "should_not_exist.txt"
    profile = SandboxProfile(
        filesystem=FileSystemPolicy(
            allowed_paths=(scratch,),
            read_only_paths=(),
            denied_paths=(tmp_path,),
        ),
        network=NetworkPolicy(),
        limits=ResourceLimits(wall_clock_s=10.0, file_size_mb=8),
        name="test_block",
    )
    cmd = [
        sys.executable,
        "-c",
        f"open({str(forbidden)!r}, 'w').write('escape')",
    ]

    async def go():
        return await sbx.execute_command(cmd, profile=profile)

    result = asyncio.run(go())
    # Either the write was blocked (non-zero exit) OR the file was not created.
    assert not forbidden.exists() or result.exit_code != 0


@_DARWIN_ONLY
def test_seatbelt_execute_callable_returns_pickled_value():
    sbx = MacosSeatbeltSandbox()

    async def go():
        return await sbx.execute_callable(
            op_add, args=(100, 200), profile=SandboxProfile.read_only()
        )

    result = asyncio.run(go())
    assert result.success is True, f"stderr={result.stderr}"
    assert result.return_value == 300


# ---------------------------------------------------------------------------
# Linux & Windows — interface-only checks off-platform
# ---------------------------------------------------------------------------


def test_linux_landlock_off_platform_is_unavailable():
    sbx = LinuxLandlockSandbox()
    assert sbx.type is SandboxType.LINUX_LANDLOCK
    if not sys.platform.startswith("linux"):
        assert sbx.is_available() is False


def test_linux_landlock_off_platform_raises_unavailable_for_execute():
    if sys.platform.startswith("linux"):
        pytest.skip("only meaningful off-Linux")
    sbx = LinuxLandlockSandbox()

    async def go():
        return await sbx.execute_command(["true"], profile=SandboxProfile.read_only())

    with pytest.raises(SandboxUnavailable):
        asyncio.run(go())


def test_windows_job_object_is_never_available_yet():
    """The Windows backend is a stub and reports unavailable on all hosts."""
    sbx = WindowsJobObjectSandbox()
    assert sbx.type is SandboxType.WINDOWS_JOB_OBJECT
    assert sbx.is_available() is False


def test_windows_job_object_execute_raises_unavailable():
    sbx = WindowsJobObjectSandbox()

    async def go():
        return await sbx.execute_command(["whoami"], profile=SandboxProfile.read_only())

    with pytest.raises(SandboxUnavailable):
        asyncio.run(go())


# ---------------------------------------------------------------------------
# get_platform_sandbox dispatch
# ---------------------------------------------------------------------------


def test_get_platform_sandbox_forbid_returns_nosandbox():
    sbx = get_platform_sandbox(preference=SandboxablePreference.FORBID)
    assert isinstance(sbx, NoSandbox)


def test_get_platform_sandbox_auto_picks_per_platform():
    sbx = get_platform_sandbox(preference=SandboxablePreference.AUTO)
    if sys.platform == "darwin":
        assert isinstance(sbx, MacosSeatbeltSandbox)
    elif sys.platform.startswith("linux"):
        # On Linux either Landlock or NoSandbox depending on host.
        assert isinstance(sbx, (LinuxLandlockSandbox, NoSandbox))
    else:
        # Windows stub never reports available, so AUTO degrades.
        assert isinstance(sbx, NoSandbox)


def test_get_platform_sandbox_require_off_windows_raises():
    """On Windows REQUIRE must raise (stub never reports available)."""
    if sys.platform != "win32":
        pytest.skip("Windows-only assertion")
    with pytest.raises(SandboxUnavailable):
        get_platform_sandbox(preference=SandboxablePreference.REQUIRE)


@_DARWIN_ONLY
def test_get_platform_sandbox_require_on_darwin_succeeds():
    sbx = get_platform_sandbox(preference=SandboxablePreference.REQUIRE)
    assert isinstance(sbx, MacosSeatbeltSandbox)


# ---------------------------------------------------------------------------
# SandboxResult shape
# ---------------------------------------------------------------------------


def test_sandbox_result_defaults():
    r = SandboxResult(success=True)
    assert r.success is True
    assert r.stdout == ""
    assert r.stderr == ""
    assert r.exit_code is None
    assert r.timed_out is False
    assert r.killed is False
    assert r.elapsed_s == 0.0
    assert r.return_value is None


def test_sandbox_result_carries_return_value():
    r = SandboxResult(success=True, return_value={"answer": 42})
    assert r.return_value == {"answer": 42}
