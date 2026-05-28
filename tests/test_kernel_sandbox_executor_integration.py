"""Integration tests for :class:`ToolExecutor` × sandbox wiring (Wave 4C).

Covers the decision matrix:

    +------------+---------------+--------+------+---------+
    | preference | safety_class  | mode   | wrap | result  |
    +============+===============+========+======+=========+
    | AUTO       | DESTRUCTIVE   | safe   | yes  | sandbox |
    | AUTO       | DESTRUCTIVE   | normal | no   | bypass  |
    | AUTO       | READ_ONLY     | safe   | no   | bypass  |
    | FORBID     | DESTRUCTIVE   | safe   | no   | bypass  |
    | REQUIRE    | (any)         | (any)  | yes  | sandbox |
    | REQUIRE    | (any) (no sb) | (any)  | n/a  | UNAVAIL |
    +------------+---------------+--------+------+---------+

The sandbox factory is overridden with a hand-rolled stub so the
assertions are deterministic on every platform; the real
``MacosSeatbeltSandbox`` is exercised by the unit tests in
``test_kernel_sandbox.py``.

The default ``HookRegistry`` installs a ``DestructiveCommandBlocker``
pre-hook that aborts every DESTRUCTIVE call *before* the sandbox
decision point — that's the policy layer's job. To test the
*containment* layer in isolation we pass an empty registry via
:func:`_make_executor`.
"""

from __future__ import annotations

from typing import Any


from brain.kernel import (
    RunBudget,
    RunContext,
    ToolErrorCode,
    ToolExecutor,
    ToolPolicy,
    ToolRegistry,
)
from brain.kernel.contracts import SafetyClass, SandboxablePreference, ToolSpec
from brain.kernel.hook_registry import HookRegistry
from brain.kernel.run_context import SafetyMode
from brain.kernel.sandbox import (
    NoSandbox,
    Sandbox,
    SandboxResult,
    SandboxType,
    SandboxUnavailable,
)


# ---------------------------------------------------------------------------
# Test infrastructure
# ---------------------------------------------------------------------------


class _StubSandbox(Sandbox):
    """Sandbox that runs callables in-process and records every call."""

    def __init__(self, *, available: bool = True, force_timeout: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self._available = available
        self._force_timeout = force_timeout

    @property
    def type(self) -> SandboxType:
        return SandboxType.NONE

    def is_available(self) -> bool:
        return self._available

    async def execute_command(self, argv, *, profile, cwd=None, env=None, stdin=None):
        self.calls.append({"kind": "command", "argv": list(argv), "profile": profile})
        return SandboxResult(success=True, exit_code=0)

    async def execute_callable(self, func, args=(), kwargs=None, *, profile):
        kwargs = kwargs or {}
        self.calls.append(
            {"kind": "callable", "func": func, "args": args, "kwargs": kwargs, "profile": profile}
        )
        if self._force_timeout:
            return SandboxResult(success=False, timed_out=True, killed=True)
        try:
            value = func(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return SandboxResult(success=False, stderr=f"{type(exc).__name__}: {exc}", exit_code=1)
        return SandboxResult(success=True, return_value=value, exit_code=0)


def _make_executor(registry, *, policy, sandbox_factory=None):
    """Construct a ToolExecutor with an empty HookRegistry.

    The default registry's ``DestructiveCommandBlocker`` pre-hook would
    pre-empt the sandbox decision; an empty registry isolates the
    containment behaviour under test.
    """
    return ToolExecutor(
        registry,
        policy=policy,
        hook_registry=HookRegistry(install_defaults=False),
        sandbox_factory=sandbox_factory,
    )


def _destructive_registry(
    fn,
    *,
    sandbox_preference: SandboxablePreference = SandboxablePreference.AUTO,
    safety_class: SafetyClass = SafetyClass.DESTRUCTIVE,
) -> ToolRegistry:
    spec = ToolSpec(
        tool_id="fs.delete",
        name="Delete file",
        safety_class=safety_class,
        idempotent=False,
        max_retries=0,
        sandbox_preference=sandbox_preference,
    )
    reg = ToolRegistry()
    reg.register(spec, fn)
    return reg


def _read_only_spec() -> ToolSpec:
    return ToolSpec(
        tool_id="vault.read",
        name="Read vault",
        safety_class=SafetyClass.READ_ONLY,
        max_retries=0,
    )


def _approved_policy() -> ToolPolicy:
    """Normal-mode policy that pre-approves ``fs.delete``.

    Without the approval override the policy would return
    REQUIRE_APPROVAL for the DESTRUCTIVE tool and the executor would
    short-circuit before reaching the sandbox decision point.
    """
    return ToolPolicy.normal(approved_tools={"fs.delete"})


def _delete_callable(path: str = "") -> dict[str, str]:
    return {"deleted": path}


def _identity_ctx(mode: SafetyMode = SafetyMode.NORMAL) -> RunContext:
    return RunContext.create(
        agent_name="ops",
        budget=RunBudget(max_tool_calls=5),
        safety_mode=mode,
    )


# ---------------------------------------------------------------------------
# Decision matrix
# ---------------------------------------------------------------------------


def test_destructive_in_safe_mode_invokes_sandbox():
    stub = _StubSandbox()
    executor = _make_executor(
        _destructive_registry(_delete_callable),
        policy=_approved_policy(),
        sandbox_factory=lambda pref: stub,
    )
    ctx = _identity_ctx(SafetyMode.SAFE)

    result = executor.execute(ctx, "fs.delete", {"path": "/tmp/foo"})

    assert result.success is True, result.error_message
    assert len(stub.calls) == 1
    assert stub.calls[0]["kind"] == "callable"
    assert stub.calls[0]["kwargs"] == {"path": "/tmp/foo"}
    assert result.data == {"deleted": "/tmp/foo"}


def test_destructive_in_strict_mode_invokes_sandbox():
    stub = _StubSandbox()
    executor = _make_executor(
        _destructive_registry(_delete_callable),
        policy=_approved_policy(),
        sandbox_factory=lambda pref: stub,
    )
    ctx = _identity_ctx(SafetyMode.STRICT)

    result = executor.execute(ctx, "fs.delete", {})

    assert result.success is True
    assert len(stub.calls) == 1


def test_destructive_in_normal_mode_bypasses_sandbox():
    stub = _StubSandbox()
    executor = _make_executor(
        _destructive_registry(_delete_callable),
        policy=_approved_policy(),
        sandbox_factory=lambda pref: stub,
    )
    ctx = _identity_ctx(SafetyMode.NORMAL)

    result = executor.execute(ctx, "fs.delete", {"path": "/x"})

    assert result.success is True
    assert len(stub.calls) == 0, "sandbox factory must not be called in NORMAL mode"


def test_read_only_in_safe_mode_bypasses_sandbox():
    stub = _StubSandbox()
    registry = ToolRegistry()
    registry.register(_read_only_spec(), lambda path="": {"content": "x"})
    executor = _make_executor(
        registry,
        policy=ToolPolicy.safe_mode(),
        sandbox_factory=lambda pref: stub,
    )
    ctx = RunContext.create(
        agent_name="reader",
        budget=RunBudget(max_tool_calls=5),
        safety_mode=SafetyMode.SAFE,
    )

    result = executor.execute(ctx, "vault.read", {"path": "notes.md"})

    assert result.success is True
    assert len(stub.calls) == 0


def test_sandbox_preference_forbid_bypasses_even_in_safe_mode():
    stub = _StubSandbox()
    executor = _make_executor(
        _destructive_registry(
            _delete_callable,
            sandbox_preference=SandboxablePreference.FORBID,
        ),
        policy=_approved_policy(),
        sandbox_factory=lambda pref: stub,
    )
    ctx = _identity_ctx(SafetyMode.SAFE)

    result = executor.execute(ctx, "fs.delete", {"path": "/x"})

    assert result.success is True
    assert len(stub.calls) == 0


def test_sandbox_preference_require_in_normal_mode_still_wraps():
    """REQUIRE forces sandboxing even in NORMAL mode + non-DESTRUCTIVE."""
    stub = _StubSandbox()
    executor = _make_executor(
        _destructive_registry(
            _delete_callable,
            sandbox_preference=SandboxablePreference.REQUIRE,
            safety_class=SafetyClass.LOCAL_WRITE,
        ),
        policy=ToolPolicy.normal(),
        sandbox_factory=lambda pref: stub,
    )
    ctx = _identity_ctx(SafetyMode.NORMAL)

    result = executor.execute(ctx, "fs.delete", {"path": "/x"})

    assert result.success is True
    assert len(stub.calls) == 1


def test_sandbox_preference_require_when_unavailable_returns_unavailable():
    """REQUIRE + factory raises SandboxUnavailable → UNAVAILABLE error."""

    def factory(pref):
        raise SandboxUnavailable("no platform sandbox here")

    executor = _make_executor(
        _destructive_registry(
            _delete_callable,
            sandbox_preference=SandboxablePreference.REQUIRE,
        ),
        policy=_approved_policy(),
        sandbox_factory=factory,
    )
    ctx = _identity_ctx(SafetyMode.NORMAL)

    result = executor.execute(ctx, "fs.delete", {"path": "/x"})

    assert result.success is False
    assert result.error_code == ToolErrorCode.UNAVAILABLE
    assert "sandbox" in result.error_message.lower()


def test_sandbox_timeout_translates_to_timeout_error():
    """SandboxResult.timed_out=True maps to ToolErrorCode.TIMEOUT."""
    stub = _StubSandbox(force_timeout=True)
    executor = _make_executor(
        _destructive_registry(_delete_callable),
        policy=_approved_policy(),
        sandbox_factory=lambda pref: stub,
    )
    ctx = _identity_ctx(SafetyMode.SAFE)

    result = executor.execute(ctx, "fs.delete", {"path": "/x"})

    assert result.success is False
    assert result.error_code == ToolErrorCode.TIMEOUT


def test_default_sandbox_factory_is_get_platform_sandbox():
    """Without an explicit factory, ToolExecutor uses get_platform_sandbox.

    READ_ONLY in NORMAL mode never engages the sandbox path, so this
    simply verifies the constructor accepts no factory and the default
    in-process path still works.
    """
    registry = ToolRegistry()
    registry.register(_read_only_spec(), lambda path="": {"content": "x"})
    executor = _make_executor(registry, policy=ToolPolicy.normal())
    ctx = RunContext.create(agent_name="r", budget=RunBudget(max_tool_calls=5))

    result = executor.execute(ctx, "vault.read", {"path": "x"})
    assert result.success is True


def test_nosandbox_used_when_factory_returns_pass_through():
    """A NoSandbox returned by the factory still routes through the
    sandbox path — exit_code=0 + return_value unwraps into result.data."""
    pass_through = NoSandbox()
    executor = _make_executor(
        _destructive_registry(_delete_callable),
        policy=_approved_policy(),
        sandbox_factory=lambda pref: pass_through,
    )
    ctx = _identity_ctx(SafetyMode.SAFE)

    result = executor.execute(ctx, "fs.delete", {"path": "/x"})

    assert result.success is True
    assert result.data == {"deleted": "/x"}


def test_sandbox_failure_returns_unexpected_error_after_retries():
    """SandboxResult.success=False (non-timeout) propagates as the
    last-retry-exhausted UNEXPECTED error."""

    class _AlwaysFailSandbox(_StubSandbox):
        async def execute_callable(self, func, args=(), kwargs=None, *, profile):
            self.calls.append({"kind": "callable"})
            return SandboxResult(success=False, stderr="sandbox said no", exit_code=137)

    stub = _AlwaysFailSandbox()
    executor = _make_executor(
        _destructive_registry(_delete_callable),
        policy=_approved_policy(),
        sandbox_factory=lambda pref: stub,
    )
    ctx = _identity_ctx(SafetyMode.SAFE)

    result = executor.execute(ctx, "fs.delete", {"path": "/x"})

    assert result.success is False
    assert result.error_code == ToolErrorCode.UNEXPECTED
    # The sandbox is the only thing that gets called.
    assert stub.calls
