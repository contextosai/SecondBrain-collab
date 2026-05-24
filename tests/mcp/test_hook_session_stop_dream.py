"""Tests for the session_stop hook's dream-cycle automation.

The hook is responsible for two things on session end:
  1. Logging a ``session_end`` event to the runtime event log (existing).
  2. Optionally running a short-lookback ``Dreamer.dream()`` cycle, gated by
     the ``SB_HOOK_DREAM`` env flag and throttled via a state-dir timestamp
     file (new).

These tests cover the throttle helpers in isolation and exercise ``main()``
end-to-end with a fake stdin and a monkey-patched factory.
"""

from __future__ import annotations

import importlib
import io
import json
import time
from pathlib import Path

import pytest

import brain.mcp.hooks.session_stop as hook_module

# Re-import to ensure we always work with a fresh module object across tests
# (the module is otherwise stateless, but this also guards against stale
# environment captured during import).
hook_module = importlib.reload(hook_module)


# ---------------------------------------------------------------------------
# Env-flag and small parsing helpers
# ---------------------------------------------------------------------------


def test_flag_enabled_defaults_on(monkeypatch):
    monkeypatch.delenv("SB_HOOK_DREAM", raising=False)
    assert hook_module._flag_enabled("SB_HOOK_DREAM") is True


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "no", "off", " Off "])
def test_flag_enabled_explicit_off(monkeypatch, value):
    monkeypatch.setenv("SB_HOOK_DREAM", value)
    assert hook_module._flag_enabled("SB_HOOK_DREAM") is False


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_flag_enabled_explicit_on(monkeypatch, value):
    monkeypatch.setenv("SB_HOOK_DREAM", value)
    assert hook_module._flag_enabled("SB_HOOK_DREAM") is True


def test_env_float_invalid_falls_back(monkeypatch):
    monkeypatch.setenv("SB_HOOK_DREAM_MIN_INTERVAL_HOURS", "not-a-number")
    assert hook_module._env_float("SB_HOOK_DREAM_MIN_INTERVAL_HOURS", 6.0) == 6.0


def test_env_int_invalid_falls_back(monkeypatch):
    monkeypatch.setenv("SB_HOOK_DREAM_LOOKBACK_DAYS", "garbage")
    assert hook_module._env_int("SB_HOOK_DREAM_LOOKBACK_DAYS", 1) == 1


# ---------------------------------------------------------------------------
# Throttle behaviour
# ---------------------------------------------------------------------------


def test_should_dream_when_file_missing(tmp_path):
    throttle = tmp_path / ".last_dream_at"
    assert hook_module._should_dream(throttle, min_interval_hours=6.0) is True


def test_should_dream_recently_run_is_blocked(tmp_path):
    throttle = tmp_path / ".last_dream_at"
    throttle.write_text(str(time.time()))
    assert hook_module._should_dream(throttle, min_interval_hours=6.0) is False


def test_should_dream_after_interval_elapses(tmp_path):
    throttle = tmp_path / ".last_dream_at"
    # 7 hours ago — outside the 6h window.
    throttle.write_text(str(time.time() - 7 * 3600))
    assert hook_module._should_dream(throttle, min_interval_hours=6.0) is True


def test_should_dream_zero_interval_disables_throttle(tmp_path):
    throttle = tmp_path / ".last_dream_at"
    throttle.write_text(str(time.time()))
    assert hook_module._should_dream(throttle, min_interval_hours=0.0) is True


def test_should_dream_handles_corrupt_file(tmp_path):
    """Garbage in the throttle file shouldn't permanently block dreaming."""
    throttle = tmp_path / ".last_dream_at"
    throttle.write_text("not-a-timestamp")
    assert hook_module._should_dream(throttle, min_interval_hours=6.0) is True


def test_stamp_throttle_writes_recent_timestamp(tmp_path):
    throttle = tmp_path / ".last_dream_at"
    before = time.time()
    hook_module._stamp_throttle(throttle)
    written = float(throttle.read_text().strip())
    assert before <= written <= time.time() + 1.0


# ---------------------------------------------------------------------------
# main() integration — fake stdin + monkey-patched dreamer / event log
# ---------------------------------------------------------------------------


class _FakeDreamReport:
    """Minimal stand-in for DreamReport — exposes the fields the hook reads."""

    def __init__(self, *, instructions: str = ""):
        self.lookback_days = 1
        self.proposed = []
        self.created_ids = []
        self.dedup_hits = 0
        self.promoted_to_ltm = 0
        self.method = "fake"
        self.instructions = instructions


class _FakeDreamer:
    def __init__(self):
        self.calls: list[dict] = []

    def dream(self, *, lookback_days: int, dry_run: bool, instructions: str | None = None):
        self.calls.append(
            {"lookback_days": lookback_days, "dry_run": dry_run, "instructions": instructions}
        )
        return _FakeDreamReport()


class _FakeEventLog:
    def __init__(self):
        self.events: list[dict] = []

    def log_event(self, **kwargs):
        self.events.append(kwargs)


@pytest.fixture
def stub_runtime(monkeypatch, tmp_path):
    """Stub out the heavy runtime/dreamer/event-log dependencies.

    Returns the (event_log, dreamer, throttle_file) triple so tests can
    assert on calls and inspect the throttle file.
    """
    fake_log = _FakeEventLog()
    fake_dreamer = _FakeDreamer()
    throttle_file = tmp_path / ".last_dream_at"

    def fake_ensure_initialized():
        return None

    monkeypatch.setattr(hook_module, "_throttle_path", lambda: throttle_file, raising=True)

    # The hook reaches into brain.cli._factory + brain.runtime.service_factory
    # inside main() and _run_dream_cycle(). Patch both call sites.
    import brain.cli._factory as factory_module
    import brain.runtime.service_factory as service_factory_module

    monkeypatch.setattr(factory_module, "get_event_log", lambda: fake_log)
    monkeypatch.setattr(factory_module, "get_dreamer", lambda: fake_dreamer)
    monkeypatch.setattr(
        service_factory_module, "ensure_runtime_initialized", fake_ensure_initialized
    )

    return fake_log, fake_dreamer, throttle_file


def _invoke_main(monkeypatch, stdin_payload: dict):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(stdin_payload)))
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        "builtins.print", lambda *a, **k: captured.setdefault("out", a[0] if a else "")
    )
    hook_module.main()
    return captured.get("out", "")


def test_main_runs_dream_when_enabled_and_unthrottled(monkeypatch, stub_runtime):
    fake_log, fake_dreamer, throttle_file = stub_runtime
    monkeypatch.setenv("SB_HOOK_DREAM", "1")
    monkeypatch.delenv("SB_HOOK_DREAM_MIN_INTERVAL_HOURS", raising=False)
    monkeypatch.delenv("SB_HOOK_DREAM_LOOKBACK_DAYS", raising=False)
    monkeypatch.delenv("SB_HOOK_DREAM_INSTRUCTIONS", raising=False)

    out = _invoke_main(monkeypatch, {"session_id": "s1", "stop_reason": "user"})

    assert len(fake_dreamer.calls) == 1
    assert fake_dreamer.calls[0]["lookback_days"] == 1
    assert fake_dreamer.calls[0]["dry_run"] is False
    assert fake_dreamer.calls[0]["instructions"] is None
    assert throttle_file.exists()
    # The session_end event always fires; the dream_after_session_end event
    # fires when the cycle runs.
    event_types = {e.get("event_type") for e in fake_log.events}
    assert "session_end" in event_types
    assert "dream_after_session_end" in event_types
    assert json.loads(out) == {"suppressOutput": True}


def test_main_forwards_instructions_env_to_dreamer(monkeypatch, stub_runtime):
    """`SB_HOOK_DREAM_INSTRUCTIONS` is plumbed through to Dreamer.dream()."""
    fake_log, fake_dreamer, _ = stub_runtime
    monkeypatch.setenv("SB_HOOK_DREAM", "1")
    monkeypatch.setenv(
        "SB_HOOK_DREAM_INSTRUCTIONS",
        "Focus on coding-style preferences; ignore one-off debugging notes.",
    )

    _invoke_main(monkeypatch, {"session_id": "s_steer", "stop_reason": "user"})

    assert len(fake_dreamer.calls) == 1
    assert (
        fake_dreamer.calls[0]["instructions"]
        == "Focus on coding-style preferences; ignore one-off debugging notes."
    )
    # Audit event should also carry the instructions for traceability.
    dream_events = [e for e in fake_log.events if e.get("event_type") == "dream_after_session_end"]
    assert dream_events
    inputs = dream_events[0].get("inputs") or {}
    assert (
        inputs.get("instructions")
        == "Focus on coding-style preferences; ignore one-off debugging notes."
    )


def test_main_omits_instructions_when_env_unset(monkeypatch, stub_runtime):
    """Unset env var means Dreamer.dream() receives instructions=None."""
    fake_log, fake_dreamer, _ = stub_runtime
    monkeypatch.setenv("SB_HOOK_DREAM", "1")
    monkeypatch.delenv("SB_HOOK_DREAM_INSTRUCTIONS", raising=False)

    _invoke_main(monkeypatch, {"session_id": "s_no_steer", "stop_reason": "user"})

    assert len(fake_dreamer.calls) == 1
    assert fake_dreamer.calls[0]["instructions"] is None


def test_main_skips_dream_when_disabled(monkeypatch, stub_runtime):
    fake_log, fake_dreamer, throttle_file = stub_runtime
    monkeypatch.setenv("SB_HOOK_DREAM", "0")

    _invoke_main(monkeypatch, {"session_id": "s2", "stop_reason": "user"})

    assert fake_dreamer.calls == []
    assert not throttle_file.exists()
    event_types = {e.get("event_type") for e in fake_log.events}
    assert "session_end" in event_types
    assert "dream_after_session_end" not in event_types


def test_main_skips_dream_when_within_throttle_window(monkeypatch, stub_runtime):
    fake_log, fake_dreamer, throttle_file = stub_runtime
    monkeypatch.setenv("SB_HOOK_DREAM", "1")
    monkeypatch.setenv("SB_HOOK_DREAM_MIN_INTERVAL_HOURS", "6")
    # Simulate a dream cycle from 30 minutes ago.
    throttle_file.parent.mkdir(parents=True, exist_ok=True)
    throttle_file.write_text(str(time.time() - 30 * 60))
    stamp_before = throttle_file.read_text()

    _invoke_main(monkeypatch, {"session_id": "s3", "stop_reason": "user"})

    assert fake_dreamer.calls == []
    # Throttle file untouched — we did not stamp it again.
    assert throttle_file.read_text() == stamp_before
    # session_end is still logged unconditionally.
    assert any(e.get("event_type") == "session_end" for e in fake_log.events)


def test_main_honors_lookback_override(monkeypatch, stub_runtime):
    _, fake_dreamer, _ = stub_runtime
    monkeypatch.setenv("SB_HOOK_DREAM", "1")
    monkeypatch.setenv("SB_HOOK_DREAM_LOOKBACK_DAYS", "5")

    _invoke_main(monkeypatch, {"session_id": "s4", "stop_reason": "user"})

    assert fake_dreamer.calls[0]["lookback_days"] == 5


def test_main_clamps_lookback_to_minimum_of_one(monkeypatch, stub_runtime):
    _, fake_dreamer, _ = stub_runtime
    monkeypatch.setenv("SB_HOOK_DREAM", "1")
    # Even with a nonsensical 0 or negative override, the lookback must
    # stay >= 1 since Dreamer enforces a positive integer downstream.
    monkeypatch.setenv("SB_HOOK_DREAM_LOOKBACK_DAYS", "-3")

    _invoke_main(monkeypatch, {"session_id": "s5", "stop_reason": "user"})

    assert fake_dreamer.calls[0]["lookback_days"] == 1


def test_throttle_path_uses_state_dir(monkeypatch, tmp_path):
    """`_throttle_path` should resolve under settings.paths.state_dir."""

    class _Paths:
        state_dir = tmp_path / "fake_state"

    class _Settings:
        paths = _Paths()

    import brain.config as config_module

    monkeypatch.setattr(config_module, "get_settings", lambda: _Settings())

    resolved = hook_module._throttle_path()
    assert resolved is not None
    assert resolved.parent == _Paths.state_dir
    assert resolved.name == ".last_dream_at"
    assert _Paths.state_dir.exists()


def test_run_dream_cycle_swallows_dreamer_exception(monkeypatch, stub_runtime):
    """A broken dreamer must not bubble out and crash the hook."""
    fake_log, fake_dreamer, _ = stub_runtime

    def boom(**kwargs):
        raise RuntimeError("simulated dreamer failure")

    fake_dreamer.dream = boom  # type: ignore[assignment]
    summary = hook_module._run_dream_cycle(lookback_days=1, session_id="s6")
    assert summary is None


def test_run_dream_cycle_returns_none_when_dreamer_missing(monkeypatch, stub_runtime):
    """If the runtime can't supply a dreamer, the hook degrades silently."""
    import brain.cli._factory as factory_module

    monkeypatch.setattr(factory_module, "get_dreamer", lambda: None)
    summary = hook_module._run_dream_cycle(lookback_days=1, session_id="s7")
    assert summary is None


def test_main_writes_suppress_output_payload(monkeypatch, stub_runtime):
    """The hook must always print {"suppressOutput": true} for Claude Code."""
    monkeypatch.setenv("SB_HOOK_DREAM", "0")
    out = _invoke_main(monkeypatch, {"session_id": "s8", "stop_reason": "user"})
    assert json.loads(out) == {"suppressOutput": True}


def test_main_tolerates_empty_stdin(monkeypatch, stub_runtime):
    """If Claude Code sends nothing on stdin, the hook still completes."""
    fake_log, _, _ = stub_runtime
    monkeypatch.setenv("SB_HOOK_DREAM", "0")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        "builtins.print", lambda *a, **k: captured.setdefault("out", a[0] if a else "")
    )
    hook_module.main()
    assert json.loads(captured["out"]) == {"suppressOutput": True}
    assert any(e.get("event_type") == "session_end" for e in fake_log.events)


def test_hook_script_path_is_what_claude_settings_invokes():
    """Guards against accidental rename of the hook file referenced in
    `.claude/settings.json`."""
    repo_root = Path(__file__).resolve().parents[2]
    settings = json.loads((repo_root / ".claude" / "settings.json").read_text())
    stop_hooks = settings["hooks"]["Stop"]
    assert any(
        "brain/mcp/hooks/session_stop.py" in h["command"]
        for entry in stop_hooks
        for h in entry["hooks"]
    )
