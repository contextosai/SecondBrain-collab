"""Tests for tool availability gating in ToolRegistry."""

from __future__ import annotations

import pytest

from brain.kernel.contracts import SafetyClass, ToolSpec
from brain.kernel.tooling.registry import ToolRegistry


@pytest.fixture
def registry():
    return ToolRegistry()


def _make_spec(tool_id: str, **kwargs) -> ToolSpec:
    return ToolSpec(tool_id=tool_id, name=tool_id.replace(".", " ").title(), **kwargs)


# ---------------------------------------------------------------------------
# check_fn basics
# ---------------------------------------------------------------------------


class TestCheckFn:
    def test_no_check_fn_always_available(self, registry):
        spec = _make_spec("vault.read")
        registry.register(spec, fn=lambda: None)
        assert registry.is_available("vault.read")

    def test_check_fn_true(self, registry):
        spec = _make_spec("search.web")
        registry.register(spec, fn=lambda: None, check_fn=lambda: True)
        assert registry.is_available("search.web")

    def test_check_fn_false(self, registry):
        spec = _make_spec("search.web")
        registry.register(spec, fn=lambda: None, check_fn=lambda: False)
        assert not registry.is_available("search.web")

    def test_check_fn_exception_treated_unavailable(self, registry):
        def broken():
            raise RuntimeError("service down")

        spec = _make_spec("broken.tool")
        registry.register(spec, fn=lambda: None, check_fn=broken)
        assert not registry.is_available("broken.tool")

    def test_unregistered_tool_unavailable(self, registry):
        assert not registry.is_available("nonexistent.tool")

    def test_unregister_removes_check_fn(self, registry):
        spec = _make_spec("temp.tool")
        registry.register(spec, fn=lambda: None, check_fn=lambda: True)
        assert registry.is_available("temp.tool")
        registry.unregister("temp.tool")
        assert not registry.is_available("temp.tool")


# ---------------------------------------------------------------------------
# requires_env auto check_fn
# ---------------------------------------------------------------------------


class TestRequiresEnv:
    def test_auto_check_from_requires_env(self, registry, monkeypatch):
        spec = _make_spec("api.call", requires_env=["MY_API_KEY"])
        registry.register(spec, fn=lambda: None)

        # Env var not set → unavailable
        monkeypatch.delenv("MY_API_KEY", raising=False)
        assert not registry.is_available("api.call")

        # Env var set → available
        monkeypatch.setenv("MY_API_KEY", "sk-test123")
        assert registry.is_available("api.call")

    def test_multiple_env_vars(self, registry, monkeypatch):
        spec = _make_spec("cloud.deploy", requires_env=["AWS_KEY", "AWS_SECRET"])
        registry.register(spec, fn=lambda: None)

        monkeypatch.delenv("AWS_KEY", raising=False)
        monkeypatch.delenv("AWS_SECRET", raising=False)
        assert not registry.is_available("cloud.deploy")

        monkeypatch.setenv("AWS_KEY", "key")
        assert not registry.is_available("cloud.deploy")  # still missing AWS_SECRET

        monkeypatch.setenv("AWS_SECRET", "secret")
        assert registry.is_available("cloud.deploy")

    def test_explicit_check_fn_overrides_requires_env(self, registry, monkeypatch):
        spec = _make_spec("custom.tool", requires_env=["SOME_VAR"])
        registry.register(spec, fn=lambda: None, check_fn=lambda: True)
        # Even without env var, explicit check_fn wins
        monkeypatch.delenv("SOME_VAR", raising=False)
        assert registry.is_available("custom.tool")


# ---------------------------------------------------------------------------
# available_only filtering
# ---------------------------------------------------------------------------


class TestAvailableOnlyFiltering:
    def test_list_all_available_only(self, registry):
        registry.register(_make_spec("tool.a"), fn=lambda: None, check_fn=lambda: True)
        registry.register(_make_spec("tool.b"), fn=lambda: None, check_fn=lambda: False)
        registry.register(_make_spec("tool.c"), fn=lambda: None)  # no check = available

        all_specs = registry.list_all()
        assert len(all_specs) == 3

        available = registry.list_all(available_only=True)
        available_ids = [s.tool_id for s in available]
        assert "tool.a" in available_ids
        assert "tool.c" in available_ids
        assert "tool.b" not in available_ids

    def test_list_ids_available_only(self, registry):
        registry.register(_make_spec("tool.x"), fn=lambda: None, check_fn=lambda: True)
        registry.register(_make_spec("tool.y"), fn=lambda: None, check_fn=lambda: False)

        assert registry.list_ids(available_only=True) == ["tool.x"]

    def test_filter_by_safety_available_only(self, registry):
        registry.register(
            _make_spec("safe.tool", safety_class=SafetyClass.READ_ONLY),
            fn=lambda: None,
            check_fn=lambda: True,
        )
        registry.register(
            _make_spec("safe.unavail", safety_class=SafetyClass.READ_ONLY),
            fn=lambda: None,
            check_fn=lambda: False,
        )

        results = registry.filter_by_safety(SafetyClass.READ_ONLY, available_only=True)
        assert len(results) == 1
        assert results[0].tool_id == "safe.tool"

    def test_filter_for_agent_available_only(self, registry):
        registry.register(
            _make_spec("agent.tool", allowlisted_agents=["bot1"]),
            fn=lambda: None,
            check_fn=lambda: True,
        )
        registry.register(
            _make_spec("agent.down", allowlisted_agents=["bot1"]),
            fn=lambda: None,
            check_fn=lambda: False,
        )

        results = registry.filter_for_agent("bot1", available_only=True)
        assert len(results) == 1
        assert results[0].tool_id == "agent.tool"


# ---------------------------------------------------------------------------
# register_fn convenience
# ---------------------------------------------------------------------------


class TestRegisterFn:
    def test_register_fn_with_check(self, registry):
        registry.register_fn(
            tool_id="quick.tool",
            name="Quick Tool",
            fn=lambda: "ok",
            check_fn=lambda: True,
        )
        assert registry.is_available("quick.tool")

    def test_register_fn_with_requires_env(self, registry, monkeypatch):
        monkeypatch.setenv("TEST_KEY", "val")
        spec = registry.register_fn(
            tool_id="env.tool",
            name="Env Tool",
            fn=lambda: "ok",
            requires_env=["TEST_KEY"],
        )
        assert registry.is_available("env.tool")
        assert spec.requires_env == ["TEST_KEY"]
