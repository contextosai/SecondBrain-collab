"""Tests for pre/post tool hooks on AgentCallbacks."""

from __future__ import annotations

from typing import Any

import pytest

from brain.agent.callbacks import (
    PreToolResult,
    NullCallbacks,
    CompositeCallbacks,
    LoggingCallbacks,
)


class TestPreToolResult:
    def test_defaults(self) -> None:
        r = PreToolResult()
        assert r.allow is True
        assert r.arguments is None
        assert r.reason is None

    def test_blocked(self) -> None:
        r = PreToolResult(allow=False, reason="test block")
        assert r.allow is False
        assert r.reason == "test block"

    def test_modified_args(self) -> None:
        r = PreToolResult(arguments={"key": "new"})
        assert r.arguments == {"key": "new"}

    def test_frozen(self) -> None:
        r = PreToolResult()
        with pytest.raises(AttributeError):
            r.allow = False  # type: ignore[misc]


class TestNullCallbacksHooks:
    def test_pre_tool_use_allows(self) -> None:
        cb = NullCallbacks()
        result = cb.on_pre_tool_use("test_tool", {"arg": 1})
        assert result.allow is True
        assert result.arguments is None

    def test_post_tool_use_passthrough(self) -> None:
        cb = NullCallbacks()
        data = {"output": "result"}
        result = cb.on_post_tool_use("test_tool", {"arg": 1}, data)
        assert result is data


class TestCompositeCallbacksHooks:
    def test_pre_hook_block_short_circuits(self) -> None:
        class BlockingCb(NullCallbacks):
            def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
                return PreToolResult(allow=False, reason="blocked")

        class PassCb(NullCallbacks):
            called = False

            def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
                self.called = True
                return PreToolResult()

        blocker = BlockingCb()
        passer = PassCb()
        composite = CompositeCallbacks([blocker, passer])
        result = composite.on_pre_tool_use("tool", {"arg": 1})
        assert result.allow is False
        assert result.reason == "blocked"
        assert not passer.called  # short-circuited

    def test_pre_hook_args_flow_through(self) -> None:
        class ModifyCb(NullCallbacks):
            def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
                return PreToolResult(arguments={**arguments, "extra": True})

        class CheckCb(NullCallbacks):
            received_args: dict[str, Any] = {}

            def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
                self.received_args = arguments
                return PreToolResult()

        modifier = ModifyCb()
        checker = CheckCb()
        composite = CompositeCallbacks([modifier, checker])
        result = composite.on_pre_tool_use("tool", {"key": "val"})
        assert result.allow is True
        assert checker.received_args.get("extra") is True
        # Final arguments should have the modification
        assert result.arguments is not None
        assert result.arguments.get("extra") is True

    def test_post_hook_results_chain(self) -> None:
        class AddFieldCb(NullCallbacks):
            def on_post_tool_use(
                self, name: str, arguments: dict[str, Any], result: dict[str, Any]
            ) -> dict[str, Any]:
                return {**result, "enriched": True}

        composite = CompositeCallbacks([AddFieldCb()])
        out = composite.on_post_tool_use("tool", {}, {"data": 1})
        assert out["data"] == 1
        assert out["enriched"] is True

    def test_post_hook_exception_swallowed(self) -> None:
        class FailCb(NullCallbacks):
            def on_post_tool_use(
                self, name: str, arguments: dict[str, Any], result: dict[str, Any]
            ) -> dict[str, Any]:
                raise RuntimeError("boom")

        class GoodCb(NullCallbacks):
            def on_post_tool_use(
                self, name: str, arguments: dict[str, Any], result: dict[str, Any]
            ) -> dict[str, Any]:
                return {**result, "good": True}

        composite = CompositeCallbacks([FailCb(), GoodCb()])
        # FailCb exception should be swallowed, GoodCb should still run
        out = composite.on_post_tool_use("tool", {}, {"data": 1})
        assert out.get("good") is True

    def test_all_allow_returns_merged_args(self) -> None:
        composite = CompositeCallbacks([NullCallbacks(), NullCallbacks()])
        result = composite.on_pre_tool_use("tool", {"k": "v"})
        assert result.allow is True


class TestLoggingCallbacksHooks:
    def test_pre_tool_logged(self) -> None:
        cb = LoggingCallbacks()
        result = cb.on_pre_tool_use("tool_x", {"arg": 1})
        assert result.allow is True
        events = cb.get_events()
        assert any(e["type"] == "pre_tool_use" for e in events)

    def test_post_tool_logged(self) -> None:
        cb = LoggingCallbacks()
        cb.on_post_tool_use("tool_x", {"arg": 1}, {"ok": True})
        events = cb.get_events()
        assert any(e["type"] == "post_tool_use" for e in events)
