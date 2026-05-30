"""Tests for :class:`brain.kernel.audit.DecisionAuditHook` — PRE→PERMISSION→POST joining.

Covers:
  * Happy path PRE → POST writes one terminal row with outcome="succeeded".
  * PRE → PERMISSION_REQUEST → POST: decision flips to "prompt" and approver="user".
  * Failed POST writes outcome="failed" + error.
  * PRE without POST → reaped as "abandoned" after the deadline.
  * POST without PRE writes a best-effort terminal row.
  * Hook always returns HookResult.CONTINUE.
  * enable_default_audit_hook is idempotent (no double-registration).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from brain.kernel.audit import (
    AuditLogWriter,
    DecisionAuditHook,
    reset_default_audit_writer,
)
from brain.kernel.hook_registry import (
    HookRegistry,
    disable_default_audit_hook,
    enable_default_audit_hook,
    get_default_audit_hook,
)
from brain.kernel.hooks import (
    HookEvent,
    HookResult,
    PermissionRequestPayload,
    PostToolUsePayload,
    PreToolUsePayload,
)


# ---------------------------------------------------------------------------
# Fixtures + helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset():
    reset_default_audit_writer()
    yield
    reset_default_audit_writer()


@pytest.fixture
def writer(tmp_path: Path) -> AuditLogWriter:
    return AuditLogWriter(audit_dir=tmp_path / "audit")


@pytest.fixture
def hook(writer: AuditLogWriter) -> DecisionAuditHook:
    return DecisionAuditHook(writer=writer, abandon_after_s=5.0)


def _read_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _pre(
    call_id: str, *, tool: str = "vault.search", args: dict | None = None
) -> PreToolUsePayload:
    return PreToolUsePayload(
        event=HookEvent.PRE_TOOL_USE,
        run_id="r1",
        agent_name="agent-a",
        ts="2026-05-28T20:00:00+00:00",
        tool_name=tool,
        call_id=call_id,
        arguments=args or {},
    )


def _perm(
    call_id: str, *, tool: str = "vault.search", justification: str | None = "approve please"
) -> PermissionRequestPayload:
    return PermissionRequestPayload(
        event=HookEvent.PERMISSION_REQUEST,
        run_id="r1",
        agent_name="agent-a",
        ts="2026-05-28T20:00:01+00:00",
        tool_name=tool,
        call_id=call_id,
        arguments={},
        justification=justification,
    )


def _post(
    call_id: str,
    *,
    success: bool = True,
    error: str | None = None,
    latency_ms: float = 12.5,
    tool: str = "vault.search",
) -> PostToolUsePayload:
    return PostToolUsePayload(
        event=HookEvent.POST_TOOL_USE,
        run_id="r1",
        agent_name="agent-a",
        ts="2026-05-28T20:00:02+00:00",
        tool_name=tool,
        call_id=call_id,
        success=success,
        error=error,
        latency_ms=latency_ms,
    )


# ---------------------------------------------------------------------------
# PRE → POST happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pre_then_post_writes_terminal_row(hook, writer):
    outcome = await hook.on_pre_tool_use(_pre("c1"))
    assert outcome.result == HookResult.CONTINUE
    assert hook.inflight_count() == 1

    outcome = await hook.on_post_tool_use(_post("c1"))
    assert outcome.result == HookResult.CONTINUE
    assert hook.inflight_count() == 0

    rows = _read_rows(writer.path_for())
    assert len(rows) == 1
    row = rows[0]
    assert row["call_id"] == "c1"
    assert row["outcome"] == "succeeded"
    assert row["approver"] is None
    assert row["decision"] == "allow"


@pytest.mark.asyncio
async def test_pre_redacts_arguments(hook, writer):
    secret = "sk-ant-api03-" + "A" * 80
    await hook.on_pre_tool_use(_pre("c2", args={"api_key": secret, "q": "hello"}))
    await hook.on_post_tool_use(_post("c2"))
    rows = _read_rows(writer.path_for())
    args = rows[0]["arguments_redacted"]
    # The Anthropic-key-shaped value must not survive in cleartext.
    assert secret not in json.dumps(args)
    # Non-secret value is preserved.
    assert args.get("q") == "hello"


# ---------------------------------------------------------------------------
# PRE → PERMISSION → POST
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pre_permission_post_records_prompt_decision(hook, writer):
    await hook.on_pre_tool_use(_pre("c3"))
    await hook.on_permission_request(_perm("c3", justification="needs admin"))
    await hook.on_post_tool_use(_post("c3"))

    rows = _read_rows(writer.path_for())
    assert len(rows) == 1
    row = rows[0]
    assert row["decision"] == "prompt"
    assert row["approver"] == "user"
    assert "needs admin" in row["justifications"]


@pytest.mark.asyncio
async def test_permission_without_pre_synthesises_inflight(hook, writer):
    # PERMISSION arrives before PRE (or PRE was lost). The hook should
    # synthesise an in-flight row marked decision=prompt.
    await hook.on_permission_request(_perm("c4"))
    assert hook.inflight_count() == 1
    await hook.on_post_tool_use(_post("c4"))
    rows = _read_rows(writer.path_for())
    assert len(rows) == 1
    assert rows[0]["decision"] == "prompt"


# ---------------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_with_error_writes_failed_outcome(hook, writer):
    await hook.on_pre_tool_use(_pre("c5"))
    await hook.on_post_tool_use(_post("c5", success=False, error="boom"))
    rows = _read_rows(writer.path_for())
    assert rows[0]["outcome"] == "failed"
    assert rows[0]["error"] == "boom"


@pytest.mark.asyncio
async def test_post_without_pre_writes_best_effort_row(hook, writer):
    await hook.on_post_tool_use(_post("c6"))
    rows = _read_rows(writer.path_for())
    assert len(rows) == 1
    assert rows[0]["call_id"] == "c6"
    assert rows[0]["outcome"] == "succeeded"


# ---------------------------------------------------------------------------
# Reaper
# ---------------------------------------------------------------------------


def test_reaper_emits_abandoned_after_deadline(writer):
    # Custom clock so the test advances time deterministically.
    fake_clock = {"t": 1000.0}

    def clock() -> float:
        return fake_clock["t"]

    h = DecisionAuditHook(writer=writer, abandon_after_s=5.0, clock=clock)

    async def go():
        await h.on_pre_tool_use(_pre("c7"))

    asyncio.run(go())
    assert h.inflight_count() == 1

    # Advance past the deadline.
    fake_clock["t"] += 6.0
    reaped = h.reap_abandoned()
    assert reaped == 1
    assert h.inflight_count() == 0

    rows = _read_rows(writer.path_for())
    assert len(rows) == 1
    assert rows[0]["outcome"] == "abandoned"
    assert "before POST_TOOL_USE" in rows[0]["error"]


def test_reap_abandoned_returns_zero_when_nothing_to_reap(hook):
    assert hook.reap_abandoned() == 0


# ---------------------------------------------------------------------------
# Registry installation
# ---------------------------------------------------------------------------


def test_enable_default_audit_hook_registers_all_three_events(writer):
    reg = HookRegistry()
    hook = enable_default_audit_hook(registry=reg, writer=writer)
    assert isinstance(hook, DecisionAuditHook)
    assert len(reg.event_hooks_for(HookEvent.PRE_TOOL_USE)) == 1
    assert len(reg.event_hooks_for(HookEvent.PERMISSION_REQUEST)) == 1
    assert len(reg.event_hooks_for(HookEvent.POST_TOOL_USE)) == 1


def test_enable_default_audit_hook_is_idempotent(writer):
    reg = HookRegistry()
    h1 = enable_default_audit_hook(registry=reg, writer=writer)
    h2 = enable_default_audit_hook(registry=reg, writer=writer)
    # Same hook instance — no double-registration.
    assert h1 is h2
    assert len(reg.event_hooks_for(HookEvent.PRE_TOOL_USE)) == 1


def test_disable_default_audit_hook_removes_registrations(writer):
    reg = HookRegistry()
    enable_default_audit_hook(registry=reg, writer=writer)
    disable_default_audit_hook(registry=reg)
    assert reg.event_hooks_for(HookEvent.PRE_TOOL_USE) == []
    assert reg.event_hooks_for(HookEvent.PERMISSION_REQUEST) == []
    assert reg.event_hooks_for(HookEvent.POST_TOOL_USE) == []


def test_get_default_audit_hook_returns_none_when_absent():
    reg = HookRegistry()
    assert get_default_audit_hook(registry=reg) is None


def test_get_default_audit_hook_returns_hook_when_present(writer):
    reg = HookRegistry()
    h = enable_default_audit_hook(registry=reg, writer=writer)
    assert get_default_audit_hook(registry=reg) is h
