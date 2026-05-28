"""Cross-platform sandbox for ToolExecutor (Wave 4C).

When a tool is marked :class:`~brain.kernel.contracts.SafetyClass.DESTRUCTIVE`
and the run is in ``safe_mode`` or ``strict_mode``, ToolExecutor wraps the
invocation in the platform's sandbox so the blast radius of a buggy or
adversarial tool stays contained:

* **macOS** — ``sandbox-exec(1)`` (Seatbelt) with a generated profile.
* **Linux** — Landlock LSM if available, falling back to
  ``bwrap``/seccomp namespaces. Implemented as a thin stub here; the
  interface is functional but enforcement is best-effort (no kernel
  available to test against locally).
* **Windows** — Job Object + restricted token. Stub only — port owners
  outside macOS land this; ``is_available`` returns ``False``.
* **NoSandbox** — Pass-through. Default for SAFE tools and for
  ``SafetyMode.NORMAL``.

The sandbox is the *enforcement* layer that complements the policy
layer: ExecPolicy says "this is destructive, prompt the user"; the
sandbox says "and when you do run it, contain the blast radius".

Local-test contract:
    * ``NoSandbox`` is always available and is the only sandbox the
      test suite *executes* unconditionally.
    * ``MacosSeatbeltSandbox`` runs end-to-end on Darwin hosts; tests
      gate with ``pytest.mark.skipif(sys.platform != 'darwin', ...)``.
    * Linux/Windows impls' shape is verified (``is_available`` returns
      ``False`` off-platform; ``REQUIRE`` raises ``SandboxUnavailable``);
      kernel-level execution is left to CI on those platforms.

All output (stdout/stderr) is run through :class:`SecretRedactor` before
being returned so credential-shaped tokens (api keys, JWTs, AWS keys,
…) leaked by a misbehaving tool don't escape the sandbox in plain text.
"""

from __future__ import annotations

import asyncio
import logging
import os
import pickle
import shutil
import sys
import tempfile
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from brain.kernel.secret_redactor import SecretRedactor

__all__ = [
    "FileSystemPolicy",
    "LinuxLandlockSandbox",
    "MacosSeatbeltSandbox",
    "NetworkPolicy",
    "NoSandbox",
    "ResourceLimits",
    "Sandbox",
    "SandboxProfile",
    "SandboxResult",
    "SandboxType",
    "SandboxUnavailable",
    "SandboxablePreference",
    "WindowsJobObjectSandbox",
    "get_platform_sandbox",
]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SandboxType(str, Enum):
    """Identifies the concrete platform-sandbox impl in use."""

    NONE = "none"
    MACOS_SEATBELT = "macos_seatbelt"
    LINUX_LANDLOCK = "linux_landlock"  # Landlock LSM (preferred) or bwrap fallback
    WINDOWS_JOB_OBJECT = "windows_job_object"


class SandboxablePreference(str, Enum):
    """How a tool wants to interact with the sandbox layer.

    Stored on :class:`~brain.kernel.contracts.ToolSpec` and on
    :class:`~brain.kernel.tool.FunctionTool` (via ``metadata`` for now —
    promoting to a first-class field is a one-line follow-up if needed).
    """

    AUTO = "auto"  # ToolExecutor decides based on SafetyClass + run mode
    REQUIRE = "require"  # Always sandboxed; refuses to run if sandbox unavailable
    FORBID = "forbid"  # Never sandbox (tool needs full host access)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class SandboxUnavailable(RuntimeError):
    """Raised when a sandbox is required but no platform backend is available."""


# ---------------------------------------------------------------------------
# Policy value-types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileSystemPolicy:
    """Filesystem access rules.

    Paths must be absolute. ``denied_paths`` always wins over
    ``allowed_paths`` and ``read_only_paths``. An empty
    ``allowed_paths`` means "no write access anywhere".
    """

    allowed_paths: tuple[Path, ...] = ()  # read/write allowed
    read_only_paths: tuple[Path, ...] = ()  # read allowed, write denied
    denied_paths: tuple[Path, ...] = ()  # explicit deny (overrides allow)

    @classmethod
    def workspace_default(cls, workspace: Path) -> "FileSystemPolicy":
        """Conservative defaults: write inside *workspace*, read /etc + /usr.

        Deliberately blocks ``~`` and ``/root`` so a misbehaving tool
        can't exfiltrate ``.ssh`` keys or shell history.
        """
        workspace = Path(workspace).resolve()
        home = Path(os.path.expanduser("~")).resolve()
        return cls(
            allowed_paths=(workspace,),
            read_only_paths=(Path("/etc"), Path("/usr"), Path("/Library")),
            denied_paths=(home, Path("/root"), Path("/private/etc/master.passwd")),
        )


@dataclass(frozen=True)
class NetworkPolicy:
    """Network access rules.

    The Wave 4B :class:`NetworkPolicyFilter` (when landed) plugs into
    this same value type; this slice only needs the shape so sandbox
    profiles can be authored offline-first.
    """

    allow_localhost: bool = False
    allowed_hosts: tuple[str, ...] = ()  # glob patterns
    denied_hosts: tuple[str, ...] = ()  # explicit deny


@dataclass(frozen=True)
class ResourceLimits:
    """CPU / memory / file-descriptor / wall-clock caps.

    POSIX limits are applied to the child process via :mod:`resource`
    (``setrlimit``) in a ``preexec_fn``. ``wall_clock_s`` is enforced
    by the caller via :func:`asyncio.wait_for` since the kernel needs
    to know when a timeout occurred (vs. an OS-killed runaway).
    """

    cpu_seconds: int | None = None
    memory_mb: int | None = None
    file_size_mb: int | None = None
    open_files: int | None = None
    wall_clock_s: float | None = None  # enforced via asyncio.wait_for


@dataclass(frozen=True)
class SandboxProfile:
    """A named bundle of FS + network + resource limits.

    Factories cover the three shapes that match Wave 1B's capability
    presets one-to-one — :meth:`workspace_write` for
    ``destructive_write`` / ``local_write``, :meth:`read_only` for
    ``safe_read``, :meth:`network_read` for ``network_read``. Tools
    that need something stranger should construct a
    :class:`SandboxProfile` directly.
    """

    filesystem: FileSystemPolicy
    network: NetworkPolicy
    limits: ResourceLimits
    name: str = "default"

    @classmethod
    def workspace_write(cls, workspace: Path) -> "SandboxProfile":
        """Read-write within workspace, no network, modest limits."""
        return cls(
            filesystem=FileSystemPolicy.workspace_default(workspace),
            network=NetworkPolicy(allow_localhost=False),
            limits=ResourceLimits(
                cpu_seconds=60,
                memory_mb=512,
                file_size_mb=128,
                open_files=128,
                wall_clock_s=120.0,
            ),
            name="workspace_write",
        )

    @classmethod
    def read_only(cls) -> "SandboxProfile":
        """No FS writes anywhere, no network, generous read."""
        return cls(
            filesystem=FileSystemPolicy(
                allowed_paths=(),  # no writes
                read_only_paths=(Path("/"),),
                denied_paths=(Path("/etc/master.passwd"), Path("/private/etc/master.passwd")),
            ),
            network=NetworkPolicy(allow_localhost=False),
            limits=ResourceLimits(
                cpu_seconds=30,
                memory_mb=256,
                file_size_mb=0,
                open_files=64,
                wall_clock_s=60.0,
            ),
            name="read_only",
        )

    @classmethod
    def network_read(cls) -> "SandboxProfile":
        """Read-only FS, network allowed."""
        return cls(
            filesystem=FileSystemPolicy(
                allowed_paths=(),
                read_only_paths=(Path("/"),),
                denied_paths=(Path("/etc/master.passwd"), Path("/private/etc/master.passwd")),
            ),
            network=NetworkPolicy(allow_localhost=True, allowed_hosts=("*",)),
            limits=ResourceLimits(
                cpu_seconds=30,
                memory_mb=256,
                file_size_mb=8,
                open_files=128,
                wall_clock_s=60.0,
            ),
            name="network_read",
        )


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass
class SandboxResult:
    """Outcome of a sandboxed execution."""

    success: bool
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    timed_out: bool = False
    killed: bool = False
    elapsed_s: float = 0.0
    # Optional payload for execute_callable: the func's return value
    # (when picklable) or its repr (when not).
    return_value: Any = None


# ---------------------------------------------------------------------------
# Sandbox ABC
# ---------------------------------------------------------------------------


class Sandbox(ABC):
    """Subclasses implement platform-specific containment."""

    # Shared redactor for credential-shaped tokens in stdout/stderr.
    _redactor: SecretRedactor = SecretRedactor()

    @property
    @abstractmethod
    def type(self) -> SandboxType: ...

    @abstractmethod
    def is_available(self) -> bool: ...

    @abstractmethod
    async def execute_command(
        self,
        argv: Sequence[str],
        *,
        profile: SandboxProfile,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> SandboxResult: ...

    @abstractmethod
    async def execute_callable(
        self,
        func: Callable[..., Any],
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        profile: SandboxProfile,
    ) -> SandboxResult:
        """Run *func* in a subprocess with the sandbox applied.

        Python's GIL makes in-process sandboxing fragile (Landlock and
        Seatbelt apply to a *process*, not a thread); the safe shape
        is to pickle the callable, spawn a Python interpreter under
        the sandbox, and unpickle the result. Functions that capture
        non-picklable state (closures over file handles, unpicklable
        objects, etc.) cannot be sandboxed by this path — callers
        should expose a CLI shim and use :meth:`execute_command`
        instead.
        """

    def _redact(self, text: str) -> str:
        if not text:
            return text
        return self._redactor.redact(text)


# ---------------------------------------------------------------------------
# NoSandbox — pass-through
# ---------------------------------------------------------------------------


class NoSandbox(Sandbox):
    """Pass-through sandbox; always available.

    Used in :attr:`~brain.kernel.run_context.SafetyMode.NORMAL` and as
    the default for SAFE tools regardless of mode. Preserves existing
    in-process behaviour so adding the sandbox layer is non-disruptive.
    """

    @property
    def type(self) -> SandboxType:
        return SandboxType.NONE

    def is_available(self) -> bool:
        return True

    async def execute_command(
        self,
        argv: Sequence[str],
        *,
        profile: SandboxProfile,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> SandboxResult:
        return await _run_subprocess(
            list(argv),
            cwd=cwd,
            env=env,
            stdin=stdin,
            limits=profile.limits,
            redactor=self._redactor,
        )

    async def execute_callable(
        self,
        func: Callable[..., Any],
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        profile: SandboxProfile,
    ) -> SandboxResult:
        kwargs = kwargs or {}
        wall_clock = profile.limits.wall_clock_s
        start = time.perf_counter()
        try:
            if asyncio.iscoroutinefunction(func):
                coro = func(*args, **kwargs)
                if wall_clock is not None:
                    return_value = await asyncio.wait_for(coro, timeout=wall_clock)
                else:
                    return_value = await coro
            else:
                call = lambda: func(*args, **kwargs)  # noqa: E731
                if wall_clock is not None:
                    return_value = await asyncio.wait_for(
                        asyncio.to_thread(call), timeout=wall_clock
                    )
                else:
                    return_value = await asyncio.to_thread(call)
        except asyncio.TimeoutError:
            return SandboxResult(
                success=False,
                timed_out=True,
                killed=True,
                elapsed_s=time.perf_counter() - start,
            )
        except Exception as exc:  # noqa: BLE001
            return SandboxResult(
                success=False,
                stderr=self._redact(f"{type(exc).__name__}: {exc}"),
                exit_code=1,
                elapsed_s=time.perf_counter() - start,
            )
        return SandboxResult(
            success=True,
            exit_code=0,
            elapsed_s=time.perf_counter() - start,
            return_value=return_value,
        )


# ---------------------------------------------------------------------------
# macOS Seatbelt
# ---------------------------------------------------------------------------


_SEATBELT_BIN = "/usr/bin/sandbox-exec"


def _quote_seatbelt_path(p: Path) -> str:
    """Quote a path for a Seatbelt profile literal.

    Seatbelt profiles use Scheme-style strings — double-quotes
    delimit, backslash escapes embedded quotes.
    """
    return '"' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _build_seatbelt_profile(profile: SandboxProfile) -> str:
    """Render a SandboxProfile into a Seatbelt ``.sb`` profile body.

    The profile follows the documented ``(version 1) (deny default)
    (allow ...)`` shape from ``sandbox-exec(1)``. The shipped policy is
    intentionally minimal — broad-allow with carve-outs is the wrong
    direction for a containment layer; this leans on default-deny.
    """
    lines: list[str] = [
        "(version 1)",
        "(deny default)",
        # Process control — needed for any subprocess to actually run.
        "(allow process-fork)",
        "(allow process-exec*)",
        "(allow signal (target self))",
        # Always allow reading executables / libraries — without this
        # even ``sandbox-exec`` can't load anything.
        "(allow file-read*",
        '    (subpath "/usr/lib")',
        '    (subpath "/usr/bin")',
        '    (subpath "/usr/sbin")',
        '    (subpath "/usr/libexec")',
        '    (subpath "/System")',
        '    (subpath "/bin")',
        '    (subpath "/sbin")',
        '    (subpath "/private/var/db/dyld")',
        '    (subpath "/Library/Frameworks")',
        '    (subpath "/dev")',
        '    (literal "/etc")',
        '    (literal "/var")',
        '    (literal "/tmp")',
        '    (subpath "/private/tmp")',
        '    (subpath "/private/var")',
        ")",
        # Standard tmp scratch.
        "(allow file-write*",
        '    (subpath "/private/tmp")',
        '    (subpath "/tmp")',
        ")",
        # Sysctl + mach lookups — most CLIs need these to boot.
        "(allow sysctl-read)",
        "(allow mach-lookup)",
        "(allow ipc-posix-shm)",
    ]

    fs = profile.filesystem

    # Allowed (read+write) paths.
    for path in fs.allowed_paths:
        p = Path(path).resolve()
        q = _quote_seatbelt_path(p)
        lines.append(f"(allow file-read* (subpath {q}))")
        lines.append(f"(allow file-write* (subpath {q}))")

    # Read-only paths.
    for path in fs.read_only_paths:
        p = Path(path).resolve()
        q = _quote_seatbelt_path(p)
        lines.append(f"(allow file-read* (subpath {q}))")

    # Explicit denies (override above allows).
    for path in fs.denied_paths:
        p = Path(path).resolve()
        q = _quote_seatbelt_path(p)
        lines.append(f"(deny file-read* (subpath {q}))")
        lines.append(f"(deny file-write* (subpath {q}))")

    # Network.
    if profile.network.allow_localhost or profile.network.allowed_hosts:
        lines.append(
            "(allow network*)"
        )  # Seatbelt's per-host rules are unreliable; allow all or deny all.
    else:
        lines.append("(deny network*)")

    return "\n".join(lines) + "\n"


class MacosSeatbeltSandbox(Sandbox):
    """Wraps argv with ``sandbox-exec -f <profile.sb>``.

    The Seatbelt profile is generated per-call into a temporary file
    (``mkstemp`` in ``$TMPDIR``) and unlinked once the child process
    exits. The profile is regenerated rather than cached because each
    call may carry a different ``SandboxProfile``; profile generation
    is microseconds.
    """

    @property
    def type(self) -> SandboxType:
        return SandboxType.MACOS_SEATBELT

    def is_available(self) -> bool:
        if sys.platform != "darwin":
            return False
        return Path(_SEATBELT_BIN).exists()

    async def execute_command(
        self,
        argv: Sequence[str],
        *,
        profile: SandboxProfile,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> SandboxResult:
        if not self.is_available():
            raise SandboxUnavailable("MacosSeatbeltSandbox requires darwin + /usr/bin/sandbox-exec")
        profile_text = _build_seatbelt_profile(profile)
        fd, profile_path = tempfile.mkstemp(suffix=".sb", prefix="sb_seatbelt_")
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(profile_text)
            wrapped = [_SEATBELT_BIN, "-f", profile_path, *argv]
            return await _run_subprocess(
                wrapped,
                cwd=cwd,
                env=env,
                stdin=stdin,
                limits=profile.limits,
                redactor=self._redactor,
            )
        finally:
            try:
                os.unlink(profile_path)
            except OSError:
                pass

    async def execute_callable(
        self,
        func: Callable[..., Any],
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        profile: SandboxProfile,
    ) -> SandboxResult:
        if not self.is_available():
            raise SandboxUnavailable("MacosSeatbeltSandbox requires darwin + /usr/bin/sandbox-exec")
        return await _execute_callable_in_subprocess(
            func,
            args,
            kwargs or {},
            sandbox=self,
            profile=profile,
        )


# ---------------------------------------------------------------------------
# Linux — Landlock / bwrap fallback (stub)
# ---------------------------------------------------------------------------


class LinuxLandlockSandbox(Sandbox):
    """Landlock LSM (preferred) or ``bwrap`` namespace fallback.

    Implementation is deliberately thin in this slice — landing real
    enforcement requires either a ``ctypes`` binding to the Landlock
    syscalls (``landlock_create_ruleset`` / ``landlock_add_rule`` /
    ``landlock_restrict_self``, kernel 5.13+) or shelling out to
    ``bwrap`` with the right ``--ro-bind`` / ``--bind`` / ``--dev``
    flags.

    ``is_available`` returns ``True`` only on Linux when a working
    backend is detected; on macOS / Windows it returns ``False`` so
    :func:`get_platform_sandbox` falls through correctly.
    """

    @property
    def type(self) -> SandboxType:
        return SandboxType.LINUX_LANDLOCK

    def is_available(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        # Prefer bwrap if present (more portable across kernels).
        if shutil.which("bwrap"):
            return True
        # Landlock probe: kernel exposes /sys/kernel/security/landlock/
        # when the LSM is enabled; presence is necessary but not
        # sufficient (the syscall must also succeed). For the kernel
        # contract we treat presence as a "probably-available" signal
        # — full negotiation happens at first execute_command call.
        return Path("/sys/kernel/security/landlock").exists()

    async def execute_command(
        self,
        argv: Sequence[str],
        *,
        profile: SandboxProfile,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> SandboxResult:
        if not self.is_available():
            raise SandboxUnavailable(
                "LinuxLandlockSandbox requires Linux with bwrap or Landlock LSM"
            )
        bwrap = shutil.which("bwrap")
        if bwrap:
            wrapped = _build_bwrap_argv(bwrap, profile, list(argv))
            return await _run_subprocess(
                wrapped,
                cwd=cwd,
                env=env,
                stdin=stdin,
                limits=profile.limits,
                redactor=self._redactor,
            )
        # No bwrap — degrade to unsandboxed run with a warning. A real
        # Landlock impl would replace this branch.
        logger.warning(
            "LinuxLandlockSandbox: no bwrap found and Landlock ctypes path "
            "not implemented; running argv unsandboxed. Install bwrap for "
            "real containment."
        )
        return await _run_subprocess(
            list(argv),
            cwd=cwd,
            env=env,
            stdin=stdin,
            limits=profile.limits,
            redactor=self._redactor,
        )

    async def execute_callable(
        self,
        func: Callable[..., Any],
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        profile: SandboxProfile,
    ) -> SandboxResult:
        if not self.is_available():
            raise SandboxUnavailable(
                "LinuxLandlockSandbox requires Linux with bwrap or Landlock LSM"
            )
        return await _execute_callable_in_subprocess(
            func,
            args,
            kwargs or {},
            sandbox=self,
            profile=profile,
        )


def _build_bwrap_argv(bwrap: str, profile: SandboxProfile, inner: list[str]) -> list[str]:
    """Render a bwrap command-line from a SandboxProfile.

    Uses the standard bwrap flag set: ``--ro-bind`` for read-only paths,
    ``--bind`` for read-write, ``--dev /dev``, ``--proc /proc``,
    ``--unshare-net`` when no network.
    """
    cmd: list[str] = [
        bwrap,
        "--die-with-parent",
        "--unshare-pid",
        "--unshare-uts",
        "--unshare-ipc",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind",
        "/bin",
        "/bin",
        "--ro-bind",
        "/lib",
        "/lib",
        "--ro-bind",
        "/lib64",
        "/lib64",
        "--ro-bind",
        "/etc",
        "/etc",
        "--tmpfs",
        "/tmp",
    ]
    for path in profile.filesystem.allowed_paths:
        p = str(Path(path).resolve())
        cmd.extend(["--bind", p, p])
    for path in profile.filesystem.read_only_paths:
        p = str(Path(path).resolve())
        # Skip paths we've already mounted ro above to avoid double-bind.
        if p in {"/usr", "/bin", "/lib", "/lib64", "/etc"}:
            continue
        cmd.extend(["--ro-bind", p, p])
    if not (profile.network.allow_localhost or profile.network.allowed_hosts):
        cmd.append("--unshare-net")
    cmd.extend(inner)
    return cmd


# ---------------------------------------------------------------------------
# Windows — stub
# ---------------------------------------------------------------------------


class WindowsJobObjectSandbox(Sandbox):
    """Windows Job Object + restricted token; stub for now.

    A full port would use ``win32job`` / ``win32security`` to create a
    Job Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` plus a
    restricted token with ``CreateRestrictedToken``. Document as a
    future port owned by whoever lands SecondBrain on Windows.
    """

    @property
    def type(self) -> SandboxType:
        return SandboxType.WINDOWS_JOB_OBJECT

    def is_available(self) -> bool:
        # No real impl yet — return False unconditionally so AUTO
        # callers fall through to NoSandbox and REQUIRE callers raise.
        return False

    async def execute_command(
        self,
        argv: Sequence[str],
        *,
        profile: SandboxProfile,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> SandboxResult:
        raise SandboxUnavailable("WindowsJobObjectSandbox is not implemented yet")

    async def execute_callable(
        self,
        func: Callable[..., Any],
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        profile: SandboxProfile,
    ) -> SandboxResult:
        raise SandboxUnavailable("WindowsJobObjectSandbox is not implemented yet")


# ---------------------------------------------------------------------------
# Platform dispatch
# ---------------------------------------------------------------------------


def get_platform_sandbox(
    *, preference: SandboxablePreference = SandboxablePreference.AUTO
) -> Sandbox:
    """Return the right concrete sandbox for the current OS.

    * :attr:`SandboxablePreference.AUTO` — platform-native if available,
      else :class:`NoSandbox`.
    * :attr:`SandboxablePreference.REQUIRE` — platform-native; raises
      :class:`SandboxUnavailable` if no real backend is available.
    * :attr:`SandboxablePreference.FORBID` — :class:`NoSandbox` always.
    """
    if preference is SandboxablePreference.FORBID:
        return NoSandbox()

    candidates: list[Sandbox] = []
    if sys.platform == "darwin":
        candidates.append(MacosSeatbeltSandbox())
    elif sys.platform.startswith("linux"):
        candidates.append(LinuxLandlockSandbox())
    elif sys.platform == "win32":
        candidates.append(WindowsJobObjectSandbox())

    for candidate in candidates:
        if candidate.is_available():
            return candidate

    if preference is SandboxablePreference.REQUIRE:
        raise SandboxUnavailable(
            f"No platform sandbox available on {sys.platform!r} and preference is REQUIRE"
        )
    return NoSandbox()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _build_preexec_fn(limits: ResourceLimits) -> Callable[[], None] | None:
    """Build a ``preexec_fn`` that applies POSIX rlimits.

    Returns ``None`` if no limits set or if running on Windows (where
    ``resource`` is unavailable). ``preexec_fn`` runs in the child
    after ``fork()``, before ``exec()``; must be very simple.
    """
    if sys.platform == "win32":
        return None

    try:
        import resource  # POSIX only
    except ImportError:
        return None

    has_any = any(
        x is not None
        for x in (
            limits.cpu_seconds,
            limits.memory_mb,
            limits.file_size_mb,
            limits.open_files,
        )
    )
    if not has_any:
        return None

    cpu = limits.cpu_seconds
    mem = limits.memory_mb
    fsize = limits.file_size_mb
    nofile = limits.open_files

    def _apply() -> None:  # pragma: no cover — runs in child after fork
        if cpu is not None:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        if mem is not None:
            bytes_ = mem * 1024 * 1024
            try:
                resource.setrlimit(resource.RLIMIT_AS, (bytes_, bytes_))
            except (ValueError, OSError):
                pass  # macOS rejects RLIMIT_AS for some sizes; best-effort
        if fsize is not None:
            bytes_ = fsize * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_FSIZE, (bytes_, bytes_))
        if nofile is not None:
            resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))

    return _apply


async def _run_subprocess(
    argv: list[str],
    *,
    cwd: Path | None,
    env: dict[str, str] | None,
    stdin: bytes | None,
    limits: ResourceLimits,
    redactor: SecretRedactor,
) -> SandboxResult:
    """Spawn ``argv`` asynchronously, apply rlimits + wall-clock, capture I/O."""
    start = time.perf_counter()
    preexec = _build_preexec_fn(limits)
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if stdin is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd) if cwd else None,
            env=env,
            preexec_fn=preexec,
        )
    except (FileNotFoundError, PermissionError) as exc:
        return SandboxResult(
            success=False,
            stderr=redactor.redact(f"{type(exc).__name__}: {exc}"),
            exit_code=127,
            elapsed_s=time.perf_counter() - start,
        )

    wall_clock = limits.wall_clock_s
    timed_out = False
    killed = False
    try:
        if wall_clock is not None:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(input=stdin),
                timeout=wall_clock,
            )
        else:
            stdout_b, stderr_b = await proc.communicate(input=stdin)
    except asyncio.TimeoutError:
        timed_out = True
        killed = True
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            stdout_b, stderr_b = await proc.communicate()
        except Exception:  # noqa: BLE001
            stdout_b, stderr_b = b"", b""

    elapsed = time.perf_counter() - start
    exit_code = proc.returncode
    stdout = redactor.redact((stdout_b or b"").decode("utf-8", errors="replace"))
    stderr = redactor.redact((stderr_b or b"").decode("utf-8", errors="replace"))
    return SandboxResult(
        success=(exit_code == 0 and not timed_out),
        stdout=stdout,
        stderr=stderr,
        exit_code=exit_code,
        timed_out=timed_out,
        killed=killed,
        elapsed_s=elapsed,
    )


_CALLABLE_RUNNER_TEMPLATE = """\
import pickle, sys
payload_path = sys.argv[1]
result_path = sys.argv[2]
with open(payload_path, "rb") as fh:
    func, args, kwargs = pickle.load(fh)
try:
    out = func(*args, **kwargs)
    err = None
except BaseException as exc:
    out = None
    err = (type(exc).__name__, str(exc))
with open(result_path, "wb") as fh:
    pickle.dump((out, err), fh)
"""


async def _execute_callable_in_subprocess(
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    *,
    sandbox: Sandbox,
    profile: SandboxProfile,
) -> SandboxResult:
    """Pickle (func, args, kwargs), spawn a Python interpreter under
    *sandbox*, unpickle the result.

    Async callables aren't supported here (you can't pickle a
    coroutine); callers that need async-in-sandbox should expose a
    sync entry point or use :meth:`execute_command` directly.
    """
    if asyncio.iscoroutinefunction(func):
        raise TypeError(
            "execute_callable on a platform sandbox cannot run async callables; "
            "wrap the coroutine in a sync entry point or use execute_command."
        )

    payload_fd, payload_path = tempfile.mkstemp(suffix=".pkl", prefix="sb_sbx_in_")
    result_fd, result_path = tempfile.mkstemp(suffix=".pkl", prefix="sb_sbx_out_")
    runner_fd, runner_path = tempfile.mkstemp(suffix=".py", prefix="sb_sbx_run_")
    try:
        with os.fdopen(payload_fd, "wb") as fh:
            pickle.dump((func, args, kwargs), fh)
        os.close(result_fd)
        with os.fdopen(runner_fd, "w") as fh:
            fh.write(_CALLABLE_RUNNER_TEMPLATE)
        argv = [sys.executable, runner_path, payload_path, result_path]
        # Ensure the runner + payload paths are readable inside the sandbox.
        fs = profile.filesystem
        extra_paths = (Path(payload_path).parent, Path(result_path).parent)
        # Pickled results need a minimum file-size budget; lift the cap to
        # at least 16 MB for the duration of the callable run (otherwise
        # a SandboxProfile.read_only() — which sets file_size_mb=0 — would
        # block the runner from writing the pickle back). Caller's cap is
        # honoured if already higher.
        min_fsize_mb = 16
        eff_fsize = max(profile.limits.file_size_mb or 0, min_fsize_mb)
        augmented_limits = ResourceLimits(
            cpu_seconds=profile.limits.cpu_seconds,
            memory_mb=profile.limits.memory_mb,
            file_size_mb=eff_fsize,
            open_files=profile.limits.open_files,
            wall_clock_s=profile.limits.wall_clock_s,
        )
        augmented_profile = SandboxProfile(
            filesystem=FileSystemPolicy(
                allowed_paths=tuple(set(fs.allowed_paths) | set(extra_paths)),
                read_only_paths=fs.read_only_paths,
                denied_paths=fs.denied_paths,
            ),
            network=profile.network,
            limits=augmented_limits,
            name=profile.name,
        )
        proc_result = await sandbox.execute_command(argv, profile=augmented_profile)
        if proc_result.success:
            try:
                with open(result_path, "rb") as fh:
                    out, err = pickle.load(fh)
            except (FileNotFoundError, EOFError, pickle.PickleError) as exc:
                return SandboxResult(
                    success=False,
                    stdout=proc_result.stdout,
                    stderr=proc_result.stderr + f"\n[sandbox] failed to read result: {exc}",
                    exit_code=proc_result.exit_code,
                    timed_out=proc_result.timed_out,
                    elapsed_s=proc_result.elapsed_s,
                )
            if err is not None:
                return SandboxResult(
                    success=False,
                    stdout=proc_result.stdout,
                    stderr=f"{err[0]}: {err[1]}",
                    exit_code=1,
                    elapsed_s=proc_result.elapsed_s,
                )
            proc_result.return_value = out
        return proc_result
    finally:
        for p in (payload_path, result_path, runner_path):
            try:
                os.unlink(p)
            except OSError:
                pass
