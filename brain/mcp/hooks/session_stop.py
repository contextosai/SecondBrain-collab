#!/usr/bin/env python3
"""Stop hook: log session end and optionally run a throttled dream cycle.

Reads the Claude Code stop payload from stdin and appends a lightweight
session-end event so the episodic memory has a timestamp and stop reason.

When SB_HOOK_DREAM is enabled (default on), also triggers a short-lookback
dream cycle so cross-session insights stay fresh without manual `sb brain
dream` invocations. A timestamp file under the runtime state dir throttles
back-to-back invocations.

Env flags:
  SB_HOOK_DREAM                       — set to 0/false/no/off to disable.
  SB_HOOK_DREAM_LOOKBACK_DAYS         — lookback window (default: 1).
  SB_HOOK_DREAM_MIN_INTERVAL_HOURS    — min gap between cycles (default: 6).
  SB_HOOK_DREAM_INSTRUCTIONS          — free-text steering forwarded to
                                        Dreamer.dream(instructions=...).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

_THROTTLE_FILENAME = ".last_dream_at"
_DEFAULT_LOOKBACK_DAYS = 1
_DEFAULT_MIN_INTERVAL_HOURS = 6.0


def _flag_enabled(name: str, *, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _throttle_path() -> Path | None:
    """Resolve the throttle file path inside the runtime state dir.

    Falls back to None on any settings error; the caller treats None as
    "throttling unavailable, skip the dream cycle" to stay conservative.
    """
    try:
        from brain.config import get_settings

        settings = get_settings()
        state_dir = Path(settings.paths.state_dir)
    except Exception:
        return None
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        return None
    return state_dir / _THROTTLE_FILENAME


def _should_dream(throttle_file: Path, min_interval_hours: float) -> bool:
    if min_interval_hours <= 0:
        return True
    if not throttle_file.exists():
        return True
    try:
        last = float(throttle_file.read_text().strip())
    except Exception:
        return True
    elapsed_hours = (time.time() - last) / 3600.0
    return elapsed_hours >= min_interval_hours


def _stamp_throttle(throttle_file: Path) -> None:
    try:
        throttle_file.write_text(str(time.time()))
    except Exception:
        pass


def _run_dream_cycle(
    *, lookback_days: int, session_id: str, instructions: str | None = None
) -> dict | None:
    """Best-effort dream cycle. Returns a small status dict or None on failure."""
    try:
        from brain.cli._factory import get_dreamer, get_event_log
        from brain.runtime.service_factory import ensure_runtime_initialized

        ensure_runtime_initialized()
        dreamer = get_dreamer()
        if dreamer is None:
            return None
        report = dreamer.dream(
            lookback_days=lookback_days,
            dry_run=False,
            instructions=instructions,
        )
    except Exception:
        return None

    summary = {
        "lookback_days": report.lookback_days,
        "proposed": len(report.proposed),
        "created": len(report.created_ids),
        "dedup_hits": report.dedup_hits,
        "promoted_to_ltm": report.promoted_to_ltm,
        "method": report.method,
        "instructions": report.instructions,
    }

    try:
        log = get_event_log()
        log.log_event(
            event_type="dream_after_session_end",
            actor="claude_code_hook",
            session_id=session_id or "session_stop_hook",
            inputs={
                "lookback_days": lookback_days,
                "trigger": "session_stop_hook",
                "instructions": instructions or "",
            },
            outputs=summary,
            status="completed",
            metadata={"source": "session_stop_hook"},
        )
    except Exception:
        pass

    return summary


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}

    stop_reason = payload.get("stop_reason", "unknown")
    session_id = payload.get("session_id", "")

    try:
        sys.path.insert(0, str(REPO_ROOT))
        from brain.cli._factory import get_event_log
        from brain.runtime.service_factory import ensure_runtime_initialized

        ensure_runtime_initialized()
        log = get_event_log()
        log.log_event(
            event_type="session_end",
            actor="claude_code",
            session_id=session_id or None,
            metadata={
                "stop_reason": stop_reason,
                "source": "claude_code_hook",
            },
        )
    except Exception:
        pass  # never block the session from ending

    if _flag_enabled("SB_HOOK_DREAM"):
        throttle_file = _throttle_path()
        if throttle_file is not None:
            min_interval = _env_float(
                "SB_HOOK_DREAM_MIN_INTERVAL_HOURS", _DEFAULT_MIN_INTERVAL_HOURS
            )
            if _should_dream(throttle_file, min_interval):
                lookback = max(1, _env_int("SB_HOOK_DREAM_LOOKBACK_DAYS", _DEFAULT_LOOKBACK_DAYS))
                instructions = os.environ.get("SB_HOOK_DREAM_INSTRUCTIONS") or None
                _stamp_throttle(throttle_file)
                _run_dream_cycle(
                    lookback_days=lookback,
                    session_id=session_id,
                    instructions=instructions,
                )

    print(json.dumps({"suppressOutput": True}))


if __name__ == "__main__":
    main()
