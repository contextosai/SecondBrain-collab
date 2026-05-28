"""Integration tests for DestructiveCommandBlockerHook ↔ ExecPolicy delegation.

Confirms the hook's body now defers to :func:`brain.kernel.execpolicy.
get_default_policy`, while preserving:

* The :class:`PreToolHook` Protocol contract (signature unchanged).
* The hardcoded fallback when the policy machinery is unavailable.
* The legacy ``SafetyClass.DESTRUCTIVE`` short-circuit (a destructive
  ``ToolSpec`` is still blocked regardless of the policy file).
"""

from __future__ import annotations

import logging

import pytest

from brain.kernel.contracts import SafetyClass, ToolSpec
from brain.kernel.execpolicy import reset_default_policy
from brain.kernel.hooks import DestructiveCommandBlockerHook, PreToolHook
from brain.kernel.run_context import RunContext


def _spec(tool_id: str, *, safety: SafetyClass = SafetyClass.READ_ONLY) -> ToolSpec:
    return ToolSpec(
        tool_id=tool_id,
        name=tool_id,
        description=tool_id,
        safety_class=safety,
    )


def _ctx() -> RunContext:
    return RunContext(agent_name="test")


# ---------------------------------------------------------------------------
# Protocol contract preservation
# ---------------------------------------------------------------------------


class TestHookProtocol:
    def test_satisfies_pre_tool_hook_protocol(self) -> None:
        hook = DestructiveCommandBlockerHook()
        assert isinstance(hook, PreToolHook)

    def test_before_signature_unchanged(self) -> None:
        # before(spec, args, ctx) -> dict | None
        hook = DestructiveCommandBlockerHook()
        result = hook.before(_spec("vault.search"), {"query": "x"}, _ctx())
        assert result is None


# ---------------------------------------------------------------------------
# Policy-driven gating
# ---------------------------------------------------------------------------


class TestPolicyGating:
    def setup_method(self) -> None:
        reset_default_policy()

    def teardown_method(self) -> None:
        reset_default_policy()

    def test_blocks_rm_rf_via_default_policy(self) -> None:
        hook = DestructiveCommandBlockerHook()
        with pytest.raises(RuntimeError) as exc:
            hook.before(
                _spec("shell.exec"),
                {"command": "rm -rf /tmp/foo"},
                _ctx(),
            )
        assert "blocked by policy" in str(exc.value).lower()

    def test_allows_benign_tool(self) -> None:
        hook = DestructiveCommandBlockerHook()
        # `ls -la` — explicit allow rule for vault.read won't fire on shell.exec,
        # but the heuristic fallback should not raise.
        assert (
            hook.before(
                _spec("shell.exec"),
                {"command": "ls -la"},
                _ctx(),
            )
            is None
        )

    def test_allows_explicit_vault_search(self) -> None:
        hook = DestructiveCommandBlockerHook()
        assert hook.before(_spec("vault.search"), {"query": "x"}, _ctx()) is None

    def test_prompt_decision_does_not_raise(self, caplog) -> None:
        hook = DestructiveCommandBlockerHook()
        # `git push --force` is PROMPT in default rules; the hook
        # must NOT raise — the runner's ApprovalRegistry owns prompting.
        with caplog.at_level(logging.INFO, logger="brain.kernel.execpolicy"):
            assert (
                hook.before(
                    _spec("shell.exec"),
                    {"command": "git push --force origin main"},
                    _ctx(),
                )
                is None
            )
        # Should have logged the PROMPT deferral.
        assert any("PROMPT" in r.message for r in caplog.records)

    def test_destructive_safety_class_short_circuits(self) -> None:
        hook = DestructiveCommandBlockerHook()
        with pytest.raises(RuntimeError) as exc:
            hook.before(
                _spec("dangerous.tool", safety=SafetyClass.DESTRUCTIVE),
                {},
                _ctx(),
            )
        # Legacy contract preserved: message mentions "explicit approval".
        assert "explicit approval" in str(exc.value).lower()


# ---------------------------------------------------------------------------
# Fallback when policy unavailable
# ---------------------------------------------------------------------------


class TestPolicyUnavailableFallback:
    def test_falls_back_when_get_default_policy_raises(self, monkeypatch, caplog) -> None:
        """If the policy loader raises, the hook reverts to the hardcoded
        substring blocklist — today's protection must not regress."""

        def boom(*_args, **_kwargs):
            raise RuntimeError("simulated load failure")

        import brain.kernel.execpolicy as execpolicy_mod

        monkeypatch.setattr(execpolicy_mod, "get_default_policy", boom)
        hook = DestructiveCommandBlockerHook()
        # Hardcoded substring blocklist still matches "rm -rf"
        with caplog.at_level(logging.WARNING, logger="brain.kernel.execpolicy"):
            with pytest.raises(RuntimeError) as exc:
                hook.before(
                    _spec("shell.exec"),
                    {"command": "rm -rf /tmp/foo"},
                    _ctx(),
                )
        assert "rm -rf" in str(exc.value).lower()
        assert any("falling back" in r.message.lower() for r in caplog.records)

    def test_fallback_allows_benign_command(self, monkeypatch) -> None:
        def boom(*_args, **_kwargs):
            raise RuntimeError("simulated load failure")

        import brain.kernel.execpolicy as execpolicy_mod

        monkeypatch.setattr(execpolicy_mod, "get_default_policy", boom)
        hook = DestructiveCommandBlockerHook()
        assert (
            hook.before(
                _spec("shell.exec"),
                {"command": "ls -la"},
                _ctx(),
            )
            is None
        )
