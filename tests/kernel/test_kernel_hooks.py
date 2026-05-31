"""Tests for kernel pre/post tool hooks."""

from __future__ import annotations

import pytest

from brain.kernel.contracts import SafetyClass, ToolErrorCode, ToolResult, ToolSpec
from brain.kernel.hook_registry import HookRegistry, get_hook_registry
from brain.kernel.hooks import (
    AuditLogHook,
    DestructiveCommandBlockerHook,
    MemoryWriteValidationHook,
    RateLimitHook,
    SecretScanHook,
)
from brain.kernel.run_context import RunContext

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_spec(tool_id: str = "test.tool") -> ToolSpec:
    return ToolSpec(tool_id=tool_id, name="Test Tool", safety_class=SafetyClass.READ_ONLY)


def _make_ctx() -> RunContext:
    return RunContext(agent_name="test_agent")


def _make_result(tool_id: str = "test.tool") -> ToolResult:
    return ToolResult.ok(tool_id=tool_id, data={"value": 42})


# ---------------------------------------------------------------------------
# AuditLogHook
# ---------------------------------------------------------------------------


def test_audit_log_hook_before_returns_none():
    """AuditLogHook.before() returns None (no arg override)."""
    hook = AuditLogHook()
    result = hook.before(_make_spec(), {"arg": "val"}, _make_ctx())
    assert result is None


def test_audit_log_hook_after_returns_result_unchanged():
    """AuditLogHook.after() returns the ToolResult unchanged."""
    hook = AuditLogHook()
    original = _make_result()
    returned = hook.after(_make_spec(), original, _make_ctx())
    assert returned is original


# ---------------------------------------------------------------------------
# RateLimitHook
# ---------------------------------------------------------------------------


def test_rate_limit_hook_before_is_side_effect_free():
    """RateLimitHook.before() is a no-op — admission is reserved in commit() so a
    cancelled call holds no slot. before() never counts or raises."""
    hook = RateLimitHook({"test.tool": 1})
    spec = _make_spec("test.tool")
    ctx = _make_ctx()
    for _ in range(5):
        assert hook.before(spec, {}, ctx) is None  # never raises, never counts
    assert hook._counts.get("test.tool", 0) == 0


def test_rate_limit_hook_check_is_read_only():
    """check() raises at capacity but never increments — it is the read-only
    Phase-1 admission test, distinct from the reserving commit()."""
    hook = RateLimitHook({"test.tool": 1})
    spec = _make_spec("test.tool")
    ctx = _make_ctx()
    hook.check(spec, {}, ctx)  # room: no raise
    hook.check(spec, {}, ctx)  # still room — check did not increment
    assert hook._counts.get("test.tool", 0) == 0
    hook.commit(spec, {}, ctx)  # reserve the one slot
    with pytest.raises(RuntimeError, match="Rate limit exceeded"):
        hook.check(spec, {}, ctx)  # now check denies (read-only)


def test_rate_limit_hook_allows_calls_below_limit():
    """RateLimitHook.commit() does not raise when under the limit."""
    hook = RateLimitHook({"test.tool": 3})
    spec = _make_spec("test.tool")
    ctx = _make_ctx()
    for _ in range(3):
        hook.commit(spec, {}, ctx)  # should not raise


def test_rate_limit_hook_raises_when_limit_exceeded():
    """RateLimitHook.commit() raises RuntimeError when limit exceeded."""
    hook = RateLimitHook({"test.tool": 2})
    spec = _make_spec("test.tool")
    ctx = _make_ctx()
    hook.commit(spec, {}, ctx)
    hook.commit(spec, {}, ctx)
    with pytest.raises(RuntimeError, match="Rate limit exceeded"):
        hook.commit(spec, {}, ctx)


def test_rate_limit_hook_rollback_releases_a_committed_slot():
    """RateLimitHook.rollback() releases a slot taken by commit()."""
    hook = RateLimitHook({"test.tool": 1})
    spec = _make_spec("test.tool")
    ctx = _make_ctx()
    hook.commit(spec, {}, ctx)
    with pytest.raises(RuntimeError):
        hook.commit(spec, {}, ctx)  # at limit
    hook.rollback(spec, {}, ctx)  # release the committed slot
    hook.commit(spec, {}, ctx)  # now there is room again


def test_rate_limit_hook_global_wildcard():
    """RateLimitHook respects '*' as a global cap."""
    hook = RateLimitHook({"*": 1})
    spec = _make_spec("any.tool")
    ctx = _make_ctx()
    hook.commit(spec, {}, ctx)
    with pytest.raises(RuntimeError):
        hook.commit(spec, {}, ctx)


# ---------------------------------------------------------------------------
# Governance hooks
# ---------------------------------------------------------------------------


def test_secret_scan_hook_blocks_likely_credentials():
    hook = SecretScanHook()
    with pytest.raises(RuntimeError, match="Potential secret"):
        hook.before(
            _make_spec("test.tool"),
            {"env": {"OPENAI_API_KEY": "sk-thisisnotarealkeybutlookslong"}},
            _make_ctx(),
        )


def test_destructive_command_blocker_blocks_destructive_safety_class():
    hook = DestructiveCommandBlockerHook()
    spec = ToolSpec(
        tool_id="test.destroy",
        name="Destroy",
        safety_class=SafetyClass.DESTRUCTIVE,
    )
    with pytest.raises(RuntimeError, match="Destructive tool"):
        hook.before(spec, {}, _make_ctx())


def test_memory_write_validation_requires_provenance():
    hook = MemoryWriteValidationHook()
    spec = ToolSpec(
        tool_id="memory.write",
        name="Memory Write",
        safety_class=SafetyClass.LOCAL_WRITE,
    )
    with pytest.raises(RuntimeError, match="provenance"):
        hook.before(spec, {"content": "Remember this"}, _make_ctx())
    assert (
        hook.before(spec, {"content": "Remember this", "source_uri": "note.md"}, _make_ctx())
        is None
    )


# ---------------------------------------------------------------------------
# HookRegistry — registration
# ---------------------------------------------------------------------------


def test_hook_registry_register_adds_pre_hook():
    """HookRegistry.register() stores a pre hook retrievable by pre_hooks_for."""
    reg = HookRegistry(install_defaults=False)
    hook = AuditLogHook()
    reg.register("my.tool", hook, kind="pre")
    pre = reg.pre_hooks_for("my.tool")
    assert hook in pre


def test_hook_registry_register_adds_post_hook():
    """HookRegistry.register() stores a post hook retrievable by post_hooks_for."""
    reg = HookRegistry(install_defaults=False)
    hook = AuditLogHook()
    reg.register("my.tool", hook, kind="post")
    post = reg.post_hooks_for("my.tool")
    assert hook in post


def test_hook_registry_pre_hooks_for_exact_match():
    """pre_hooks_for() matches an exact tool_id."""
    reg = HookRegistry(install_defaults=False)
    hook = AuditLogHook()
    reg.register("vault.read", hook, kind="pre")
    assert hook in reg.pre_hooks_for("vault.read")
    assert hook not in reg.pre_hooks_for("vault.write")


def test_hook_registry_pre_hooks_for_wildcard():
    """pre_hooks_for() matches the '*' wildcard pattern for any tool_id."""
    reg = HookRegistry(install_defaults=False)
    hook = AuditLogHook()
    reg.register("*", hook, kind="pre")
    assert hook in reg.pre_hooks_for("vision.analyze")
    assert hook in reg.pre_hooks_for("vault.read")


def test_hook_registry_post_hooks_for_glob_pattern():
    """post_hooks_for() matches a glob pattern like 'vision.*'."""
    reg = HookRegistry(install_defaults=False)
    hook = AuditLogHook()
    reg.register("vision.*", hook, kind="post")
    assert hook in reg.post_hooks_for("vision.analyze")
    assert hook not in reg.post_hooks_for("vault.read")


def test_hook_registry_list_all_structure():
    """HookRegistry.list_all() returns list of dicts with pattern/kind/hook_class."""
    reg = HookRegistry(install_defaults=False)
    hook = AuditLogHook()
    reg.register("*", hook, kind="pre")
    entries = reg.list_all()
    assert len(entries) == 1
    assert entries[0]["pattern"] == "*"
    assert entries[0]["kind"] == "pre"
    assert entries[0]["hook_class"] == "AuditLogHook"


def test_get_hook_registry_returns_singleton():
    """get_hook_registry() returns the same object on repeated calls."""
    r1 = get_hook_registry()
    r2 = get_hook_registry()
    assert r1 is r2


def test_hook_registry_install_defaults_false_starts_empty():
    """HookRegistry(install_defaults=False) has no entries."""
    reg = HookRegistry(install_defaults=False)
    assert reg.list_all() == []


# ---------------------------------------------------------------------------
# Integration: ToolExecutor calls pre-hooks
# ---------------------------------------------------------------------------


def test_tool_executor_calls_pre_hook(monkeypatch):
    """ToolExecutor calls pre-hooks before executing the tool."""
    from brain.kernel import ToolExecutor, ToolRegistry
    from brain.kernel.tooling import ToolPolicy

    registry = ToolRegistry()
    registry.register_fn(
        tool_id="test.echo",
        name="Echo",
        fn=lambda msg="": {"echo": msg},
        safety_class=SafetyClass.READ_ONLY,
    )

    called = []

    class SpyHook:
        def before(self, s, args, ctx):
            called.append(("before", s.tool_id))
            return None

    hook_reg = HookRegistry(install_defaults=False)
    hook_reg.register("test.echo", SpyHook(), kind="pre")

    executor = ToolExecutor(registry, policy=ToolPolicy.normal(), hook_registry=hook_reg)
    ctx = _make_ctx()
    result = executor.execute(ctx, "test.echo", {"msg": "hi"})

    assert result.success is True
    assert ("before", "test.echo") in called


def test_tool_executor_pre_hook_raise_returns_permission_denied():
    """A pre-hook that raises cancels execution and returns PERMISSION_DENIED."""
    from brain.kernel import ToolExecutor, ToolRegistry
    from brain.kernel.tooling import ToolPolicy

    registry = ToolRegistry()
    registry.register_fn(
        tool_id="test.blocked",
        name="Blocked",
        fn=lambda: {"ok": True},
        safety_class=SafetyClass.READ_ONLY,
    )

    class CancelHook:
        def before(self, spec, args, ctx):
            raise RuntimeError("hook cancelled this call")

    hook_reg = HookRegistry(install_defaults=False)
    hook_reg.register("test.blocked", CancelHook(), kind="pre")

    executor = ToolExecutor(registry, policy=ToolPolicy.normal(), hook_registry=hook_reg)
    ctx = _make_ctx()
    result = executor.execute(ctx, "test.blocked", {})

    assert result.success is False
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
