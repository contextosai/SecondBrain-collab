"""Execution isolation policy and command preflight checks."""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from brain.policies.command_safety import CommandRisk, classify_command

IsolationBackend = Literal["docker", "e2b", "local"]
NetworkMode = Literal["none", "restricted", "on"]
PreflightStatus = Literal["allowed", "approval_required", "denied"]

_WRITE_COMMANDS = frozenset(
    {
        "bash",
        "chmod",
        "chown",
        "cp",
        "mkdir",
        "mv",
        "npm",
        "rm",
        "sh",
        "touch",
        "uv",
        "zsh",
    }
)
_NETWORK_COMMANDS = frozenset({"curl", "wget", "ssh", "scp", "nc", "ncat", "ping"})


@dataclass(frozen=True)
class CommandPreflight:
    """Preflight result for a command before execution."""

    command: str
    status: PreflightStatus
    reason: str
    argv: tuple[str, ...] = field(default_factory=tuple)
    cwd: str | None = None
    backend: IsolationBackend = "local"
    network_mode: NetworkMode = "none"
    risk: CommandRisk = field(default_factory=lambda: CommandRisk(level="safe"))
    write_intent: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def allowed(self) -> bool:
        return self.status == "allowed"

    def to_dict(self) -> dict[str, object]:
        return {
            "command": self.command,
            "status": self.status,
            "reason": self.reason,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "backend": self.backend,
            "network_mode": self.network_mode,
            "risk_level": self.risk.level,
            "risk_reason": self.risk.reason,
            "write_intent": self.write_intent,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class ExecutionIsolationPolicy:
    """Deterministic policy for commands executed by agent/tool runtimes."""

    backend: IsolationBackend = "docker"
    allowed_cwd: Path | None = None
    writable_roots: tuple[Path, ...] = field(default_factory=tuple)
    network_mode: NetworkMode = "none"
    allow_unsafe_local: bool = False
    require_hard_sandbox_for_writes: bool = True
    allowed_commands: tuple[str, ...] = field(default_factory=tuple)
    denied_commands: tuple[str, ...] = field(default_factory=tuple)
    timeout_s: int = 30
    max_output_bytes: int = 10240

    @classmethod
    def local_compat(
        cls,
        *,
        allowed_cwd: Path | None = None,
        denied_commands: tuple[str, ...] = (),
        timeout_s: int = 30,
        max_output_bytes: int = 10240,
    ) -> "ExecutionIsolationPolicy":
        """Return the legacy-compatible local policy used by existing tools."""

        return cls(
            backend="local",
            allowed_cwd=allowed_cwd,
            writable_roots=((allowed_cwd.resolve(),) if allowed_cwd is not None else ()),
            network_mode="on",
            allow_unsafe_local=True,
            require_hard_sandbox_for_writes=False,
            denied_commands=denied_commands,
            timeout_s=timeout_s,
            max_output_bytes=max_output_bytes,
        )

    @property
    def hard_isolation(self) -> bool:
        return self.backend in {"docker", "e2b"}

    def command_preflight(
        self,
        command: str,
        *,
        cwd: Path | None = None,
        requires_write: bool | None = None,
        approved: bool = False,
    ) -> CommandPreflight:
        """Return the policy decision for *command* before subprocess execution."""

        argv, parse_error = _split_command(command)
        if parse_error is not None:
            return self._decision(
                command,
                "denied",
                parse_error,
                argv=argv,
                cwd=cwd,
            )

        cwd_error = self._cwd_error(cwd)
        if cwd_error is not None:
            return self._decision(command, "denied", cwd_error, argv=argv, cwd=cwd)

        risk = classify_command(command)
        write_intent = requires_write if requires_write is not None else _looks_write_like(argv)

        command_error = self._command_policy_error(argv, command)
        if command_error is not None:
            return self._decision(
                command,
                "denied",
                command_error,
                argv=argv,
                cwd=cwd,
                risk=risk,
                write_intent=write_intent,
            )

        network_error = self._network_policy_error(argv)
        if network_error is not None:
            return self._decision(
                command,
                "denied",
                network_error,
                argv=argv,
                cwd=cwd,
                risk=risk,
                write_intent=write_intent,
            )

        if risk.should_block:
            return self._decision(
                command,
                "denied",
                f"Blocked command risk: {risk.reason}",
                argv=argv,
                cwd=cwd,
                risk=risk,
                write_intent=write_intent,
            )

        if write_intent:
            write_root_error = self._write_root_error(cwd)
            if write_root_error is not None:
                return self._decision(
                    command,
                    "denied",
                    write_root_error,
                    argv=argv,
                    cwd=cwd,
                    risk=risk,
                    write_intent=write_intent,
                )

        if (
            write_intent
            and self.backend == "local"
            and self.require_hard_sandbox_for_writes
            and not self.allow_unsafe_local
        ):
            return self._decision(
                command,
                "denied",
                "Write-like command requires docker or e2b isolation",
                argv=argv,
                cwd=cwd,
                risk=risk,
                write_intent=write_intent,
            )

        if risk.needs_confirmation and not approved:
            return self._decision(
                command,
                "approval_required",
                f"Command requires approval: {risk.reason}",
                argv=argv,
                cwd=cwd,
                risk=risk,
                write_intent=write_intent,
            )

        warnings: list[str] = []
        if self.backend == "local" and write_intent and self.allow_unsafe_local:
            warnings.append("write-like command will run on the host local executor")

        return self._decision(
            command,
            "allowed",
            "command allowed by execution isolation policy",
            argv=argv,
            cwd=cwd,
            risk=risk,
            write_intent=write_intent,
            warnings=tuple(warnings),
        )

    def _decision(
        self,
        command: str,
        status: PreflightStatus,
        reason: str,
        *,
        argv: tuple[str, ...] = (),
        cwd: Path | None = None,
        risk: CommandRisk | None = None,
        write_intent: bool = False,
        warnings: tuple[str, ...] = (),
    ) -> CommandPreflight:
        return CommandPreflight(
            command=command,
            status=status,
            reason=reason,
            argv=argv,
            cwd=str(cwd.resolve()) if cwd is not None else None,
            backend=self.backend,
            network_mode=self.network_mode,
            risk=risk or CommandRisk(level="safe"),
            write_intent=write_intent,
            warnings=warnings,
        )

    def _cwd_error(self, cwd: Path | None) -> str | None:
        if cwd is None or self.allowed_cwd is None:
            return None
        try:
            resolved_cwd = cwd.resolve()
            allowed = self.allowed_cwd.resolve()
        except OSError as exc:
            return f"Could not resolve working directory: {exc}"
        if not _is_relative_to(resolved_cwd, allowed):
            return f"Working directory escapes allowed root: {resolved_cwd}"
        return None

    def _write_root_error(self, cwd: Path | None) -> str | None:
        roots = self.writable_roots
        if not roots and self.allowed_cwd is not None:
            roots = (self.allowed_cwd,)
        if not roots:
            return None
        if cwd is None:
            return (
                "Write-like command requires an explicit working directory inside a writable root"
            )

        try:
            resolved_cwd = cwd.resolve()
            resolved_roots = tuple(root.resolve() for root in roots)
        except OSError as exc:
            return f"Could not resolve writable root: {exc}"

        if any(_is_relative_to(resolved_cwd, root) for root in resolved_roots):
            return None
        roots_display = ", ".join(str(root) for root in resolved_roots)
        return f"Write-like command escapes writable roots: {roots_display}"

    def _command_policy_error(self, argv: tuple[str, ...], command: str) -> str | None:
        if not argv:
            return "Command is empty"

        executable = Path(argv[0]).name.lower()
        normalized = command.lower().strip()
        for pattern in self.denied_commands:
            denied = pattern.lower().strip()
            if not denied:
                continue
            if _matches_denied_command(denied, executable, argv, normalized):
                return f"Blocked command pattern: {pattern.strip()}"

        if self.allowed_commands:
            allowed = {item.lower() for item in self.allowed_commands}
            if executable not in allowed and argv[0].lower() not in allowed:
                return f"Command executable is not in allowlist: {argv[0]}"
        return None

    def _network_policy_error(self, argv: tuple[str, ...]) -> str | None:
        if self.network_mode != "none" or not argv:
            return None
        executable = Path(argv[0]).name.lower()
        if executable in _NETWORK_COMMANDS:
            return f"Command is blocked by network isolation policy: {executable}"
        return None


def _split_command(command: str) -> tuple[tuple[str, ...], str | None]:
    try:
        argv = tuple(shlex.split(command))
    except ValueError as exc:
        return (), f"Could not parse command: {exc}"
    if not argv:
        return (), "Command is empty"
    return argv, None


def _looks_write_like(argv: tuple[str, ...]) -> bool:
    if not argv:
        return False
    executable = Path(argv[0]).name.lower()
    if executable in _WRITE_COMMANDS:
        return True
    if executable == "git":
        return len(argv) > 1 and argv[1].lower() in {
            "add",
            "am",
            "apply",
            "checkout",
            "cherry-pick",
            "clean",
            "commit",
            "merge",
            "mv",
            "pull",
            "push",
            "rebase",
            "reset",
            "restore",
            "rm",
            "switch",
        }
    if executable in {"python", "python3", "node"}:
        return _interpreter_args_look_write_like(argv)
    if executable == "ruff":
        return len(argv) > 1 and argv[1].lower() in {"format", "check"} and "--fix" in argv
    if executable.startswith("python"):
        return _interpreter_args_look_write_like(argv)
    return False


def _interpreter_args_look_write_like(argv: tuple[str, ...]) -> bool:
    if "-c" not in argv and "-e" not in argv:
        return False
    try:
        idx = argv.index("-c")
    except ValueError:
        try:
            idx = argv.index("-e")
        except ValueError:
            return False
    code = argv[idx + 1].lower() if idx + 1 < len(argv) else ""
    return any(
        token in code
        for token in (
            ".write(",
            ".write_text(",
            ".write_bytes(",
            "open(",
            "mkdir(",
            "remove(",
            "rmtree(",
            "unlink(",
            "rename(",
            "replace(",
        )
    )


def _matches_denied_command(
    pattern: str,
    executable: str,
    argv: tuple[str, ...],
    normalized_command: str,
) -> bool:
    if any(ch.isspace() for ch in pattern) or pattern.startswith(("/", "./", "../")):
        return pattern in normalized_command
    return executable == pattern or argv[0].lower() == pattern


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def shell_exec_policy_from_settings(
    shell_exec_settings: object,
    *,
    no_network: bool = False,
) -> ExecutionIsolationPolicy:
    """Build the central command policy for configured shell_exec tools."""

    cwd_root = Path(getattr(shell_exec_settings, "cwd_root")).expanduser().resolve()
    stdout_limit = int(getattr(shell_exec_settings, "stdout_limit_bytes", 10240))
    stderr_limit = int(getattr(shell_exec_settings, "stderr_limit_bytes", 10240))
    configured_writable_roots = tuple(
        Path(root).expanduser().resolve()
        for root in getattr(shell_exec_settings, "writable_roots", ()) or ()
    )
    configured_network_mode = str(getattr(shell_exec_settings, "network_mode", "on"))
    return ExecutionIsolationPolicy(
        backend=getattr(shell_exec_settings, "isolation_backend", "local"),
        allowed_cwd=cwd_root,
        writable_roots=configured_writable_roots or (cwd_root,),
        network_mode="none" if no_network else configured_network_mode,
        allow_unsafe_local=bool(getattr(shell_exec_settings, "allow_unsafe_local", False)),
        require_hard_sandbox_for_writes=bool(
            getattr(shell_exec_settings, "require_hard_sandbox_for_writes", True)
        ),
        allowed_commands=tuple(str(item) for item in getattr(shell_exec_settings, "allowlist", ())),
        denied_commands=tuple(str(item) for item in getattr(shell_exec_settings, "denylist", ())),
        timeout_s=int(getattr(shell_exec_settings, "timeout_s", 30)),
        max_output_bytes=max(stdout_limit, stderr_limit),
    )


__all__ = [
    "CommandPreflight",
    "ExecutionIsolationPolicy",
    "IsolationBackend",
    "NetworkMode",
    "PreflightStatus",
    "shell_exec_policy_from_settings",
]
