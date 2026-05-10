"""ReplayControl — policy-aware tool-call replay suppression.

Replaces the raw ``hashlib.md5(f"{name}:{args}")`` deduplication used in the
original harness.  That approach had two correctness bugs:

  1. **Non-idempotent tools suppressed**: If the model calls a non-idempotent
     tool (e.g. ``send_email``) twice with the same args, the second call was
     silently dropped even though it *should* execute.

  2. **Failed idempotent retries suppressed**: If an idempotent tool failed on
     the first attempt (e.g. transient network error), the model might retry
     it with the same args but the harness would skip it as a "duplicate".

Policy (applied in ``should_skip``):
  - **Idempotent tool, same args, previous call SUCCEEDED** → skip (true duplicate)
  - **Idempotent tool, same args, previous call FAILED/TIMED_OUT** → allow (retry)
  - **Non-idempotent tool** → always allow
  - **No spec available** → conservative: hash-based dedup (old behaviour)
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class _CallStatus(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    DENIED = "denied"


@dataclass
class _CallRecord:
    call_key: str
    tool_name: str
    status: _CallStatus
    idempotent: bool


class ReplayControl:
    """Per-turn replay suppression with idempotency awareness.

    One instance per turn (held inside ``TurnRuntimeState``).  The harness
    calls ``record_call()`` once per completed outcome and ``should_skip()``
    once per new call before execution starts.
    """

    def __init__(self) -> None:
        # Map call_key → most recent record for that (name, args) hash
        self._history: dict[str, _CallRecord] = {}

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def should_skip(
        self, tool_name: str, arguments: dict[str, Any], spec: Any | None
    ) -> tuple[bool, str]:
        """Decide whether *this* call should be suppressed.

        Returns ``(skip, reason)`` where *reason* is a human-readable string.
        When ``skip=True`` the harness emits a ``ToolDenied(reason="duplicate")``
        outcome without executing the tool.
        """
        idempotent = _is_idempotent(spec)
        if not idempotent:
            # Non-idempotent tools are *never* suppressed
            return False, ""

        call_key = _call_key(tool_name, arguments)
        prior = self._history.get(call_key)
        if prior is None:
            return False, ""

        if prior.status == _CallStatus.SUCCESS:
            return True, f"idempotent duplicate of a successful call to '{tool_name}'"

        # Prior call failed/timed-out → allow retry
        return False, ""

    def record_success(self, tool_name: str, arguments: dict[str, Any], spec: Any | None) -> None:
        key = _call_key(tool_name, arguments)
        self._history[key] = _CallRecord(
            call_key=key,
            tool_name=tool_name,
            status=_CallStatus.SUCCESS,
            idempotent=_is_idempotent(spec),
        )

    def record_failure(self, tool_name: str, arguments: dict[str, Any], spec: Any | None) -> None:
        key = _call_key(tool_name, arguments)
        self._history[key] = _CallRecord(
            call_key=key,
            tool_name=tool_name,
            status=_CallStatus.FAILURE,
            idempotent=_is_idempotent(spec),
        )

    def record_timeout(self, tool_name: str, arguments: dict[str, Any], spec: Any | None) -> None:
        key = _call_key(tool_name, arguments)
        self._history[key] = _CallRecord(
            call_key=key,
            tool_name=tool_name,
            status=_CallStatus.TIMEOUT,
            idempotent=_is_idempotent(spec),
        )

    def record_denied(self, tool_name: str, arguments: dict[str, Any], spec: Any | None) -> None:
        key = _call_key(tool_name, arguments)
        self._history[key] = _CallRecord(
            call_key=key,
            tool_name=tool_name,
            status=_CallStatus.DENIED,
            idempotent=_is_idempotent(spec),
        )

    def history_size(self) -> int:
        return len(self._history)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _call_key(tool_name: str, arguments: dict[str, Any]) -> str:
    """Stable hash for (tool_name, arguments)."""
    raw = f"{tool_name}:{json.dumps(arguments, sort_keys=True, ensure_ascii=True)}"
    return hashlib.md5(raw.encode()).hexdigest()


def _is_idempotent(spec: Any | None) -> bool:
    """Return the idempotent flag from a ToolSpec, defaulting to True.

    Tools without a spec are treated as idempotent (conservative dedup).
    """
    if spec is None:
        return True
    return bool(getattr(spec, "idempotent", True))
