"""Tests for the bridge handler registry + built-in handlers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.bridge import (
    HandlerContext,
    HandlerRegistry,
    ResultEnvelope,
    TaskEnvelope,
    echo_handler,
    fail_handler,
    friction_scan_handler,
    get_default_registry,
    noop_handler,
)


def _ctx(tmp_path: Path) -> HandlerContext:
    return HandlerContext(state_dir=tmp_path)


def test_echo_handler_returns_task_verbatim(tmp_path: Path) -> None:
    env = TaskEnvelope.new("hello world", source="cli")
    result = echo_handler(env, _ctx(tmp_path))
    assert result.body == "hello world"
    assert result.status == "completed"
    assert result.metadata["handler"] == "echo"


def test_noop_handler_emits_no_send_marker(tmp_path: Path) -> None:
    env = TaskEnvelope.new("ignore", source="cli")
    result = noop_handler(env, _ctx(tmp_path))
    assert result.body.startswith("[no-send]")
    assert result.status == "skipped"


def test_fail_handler_marks_failed(tmp_path: Path) -> None:
    env = TaskEnvelope.new("x", source="cli", metadata={"error": "boom"})
    result = fail_handler(env, _ctx(tmp_path))
    assert result.status == "failed"
    assert result.error == "boom"


def test_friction_scan_handler_returns_json_report(tmp_path: Path) -> None:
    env = TaskEnvelope.new("scan", source="cli")
    result = friction_scan_handler(env, _ctx(tmp_path))
    parsed = json.loads(result.body)
    assert "findings" in parsed
    assert result.metadata["handler"] == "friction.scan"


def test_registry_register_resolve_explicit_metadata(tmp_path: Path) -> None:
    reg = HandlerRegistry()
    reg.register("echo", echo_handler)
    reg.register("noop", noop_handler)
    env = TaskEnvelope.new("x", source="cli", metadata={"handler": "noop"})
    name, fn = reg.resolve(env)
    assert name == "noop"
    assert fn is noop_handler


def test_registry_resolve_falls_back_to_source_alias(tmp_path: Path) -> None:
    reg = HandlerRegistry()
    reg.register("echo", echo_handler)
    reg.register("friction.scan", friction_scan_handler)
    reg.alias_source("alerts", "friction.scan")
    env = TaskEnvelope.new("x", source="alerts")
    name, fn = reg.resolve(env)
    assert name == "friction.scan"


def test_registry_resolve_uses_default_when_present() -> None:
    reg = HandlerRegistry()
    reg.register("default", noop_handler)
    env = TaskEnvelope.new("x", source="mystery")
    name, fn = reg.resolve(env)
    assert name == "default"
    assert fn is noop_handler


def test_registry_resolve_final_fallback_is_echo() -> None:
    reg = HandlerRegistry()
    env = TaskEnvelope.new("x", source="mystery")
    name, fn = reg.resolve(env)
    assert name == "echo"
    # Verify the echo behavior even though it wasn't registered.
    result = fn(env, HandlerContext(state_dir=Path(".")))
    assert isinstance(result, ResultEnvelope)
    assert result.body == "x"


def test_registry_rejects_empty_name() -> None:
    reg = HandlerRegistry()
    with pytest.raises(ValueError):
        reg.register("", echo_handler)


def test_registry_alias_requires_registered_handler() -> None:
    reg = HandlerRegistry()
    with pytest.raises(KeyError):
        reg.alias_source("voice", "nonexistent")


def test_default_registry_lists_builtins() -> None:
    reg = get_default_registry()
    names = reg.names()
    for expected in ("echo", "noop", "friction.scan", "fail", "default"):
        assert expected in names


def test_unknown_metadata_handler_falls_through_to_source() -> None:
    reg = get_default_registry()
    reg.alias_source("alerts", "friction.scan")
    env = TaskEnvelope.new(
        "x",
        source="alerts",
        metadata={"handler": "no-such-handler"},
    )
    name, _ = reg.resolve(env)
    # Unknown explicit handler must not be honored — falls through.
    assert name == "friction.scan"
