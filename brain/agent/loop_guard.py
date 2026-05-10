"""Deterministic loop guard for repeated agent tool-call cycles."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from brain.providers.base import ToolCall


@dataclass(frozen=True)
class LoopGuardSignal:
    """Diagnostic signal emitted when a turn appears to be looping."""

    status: str
    signal: str
    reason: str
    repeat_count: int
    max_repeats: int
    tool_names: list[str]
    signature: str
    step: int

    def to_payload(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "signal": self.signal,
            "reason": self.reason,
            "repeat_count": self.repeat_count,
            "max_repeats": self.max_repeats,
            "tool_names": list(self.tool_names),
            "signature": self.signature,
            "step": self.step,
        }


class AgentLoopGuard:
    """Detect repeated tool-call signatures within one bounded turn."""

    def __init__(self, *, max_repeats: int = 3) -> None:
        self.max_repeats = max(2, int(max_repeats))
        self._counts: dict[str, int] = {}
        self._warned: set[str] = set()

    def observe_tool_calls(
        self, tool_calls: list[ToolCall], *, step: int
    ) -> LoopGuardSignal | None:
        """Return a warning/block signal for repeated tool-call cycles."""
        if not tool_calls:
            return None

        canonical = sorted(
            (_canonical_tool_call(call) for call in tool_calls),
            key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=True),
        )
        raw_signature = json.dumps(canonical, sort_keys=True, ensure_ascii=True)
        signature = hashlib.sha256(raw_signature.encode("utf-8")).hexdigest()[:16]
        repeat_count = self._counts.get(signature, 0) + 1
        self._counts[signature] = repeat_count
        tool_names = [str(item["name"]) for item in canonical]

        if repeat_count >= self.max_repeats:
            return LoopGuardSignal(
                status="blocked",
                signal="repeated_tool_signature",
                reason=(
                    "The model requested the same tool-call cycle repeatedly; "
                    "the turn was stopped before executing it again."
                ),
                repeat_count=repeat_count,
                max_repeats=self.max_repeats,
                tool_names=tool_names,
                signature=signature,
                step=step,
            )

        if repeat_count == self.max_repeats - 1 and signature not in self._warned:
            self._warned.add(signature)
            return LoopGuardSignal(
                status="warning",
                signal="repeated_tool_signature",
                reason="The model repeated the same tool-call cycle and may be stuck.",
                repeat_count=repeat_count,
                max_repeats=self.max_repeats,
                tool_names=tool_names,
                signature=signature,
                step=step,
            )

        return None


def _canonical_tool_call(call: ToolCall) -> dict[str, Any]:
    return {
        "name": str(call.name or ""),
        "arguments": _strip_volatile_keys(
            call.arguments if isinstance(call.arguments, dict) else {}
        ),
    }


def _strip_volatile_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _strip_volatile_keys(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if not str(key).startswith("_") and str(key) != "tool_call_id"
        }
    if isinstance(value, list):
        return [_strip_volatile_keys(item) for item in value]
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


__all__ = ["AgentLoopGuard", "LoopGuardSignal"]
