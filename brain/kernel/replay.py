"""Replay packets — reproduce a run without live effects (Survival Layer).

"Replay is the real audit log." A trace tells you what happened; a replay packet
lets you *re-run it deterministically* — same inputs, same recorded tool outputs,
same pinned versions — and check the agent still produces the same path and
answer. It closes harness-audit control #36 ("replayability: pinned inputs,
context, tool outputs, policies, all versions").

A :class:`ReplayPacket` pins everything a faithful re-run needs:

* the original input and the ``context_snapshot_hash`` it compiled against,
* every tool output the run observed (keyed by ``call_id``),
* the release versions in force (model, provider, pack, policy bundle).

Replaying feeds those recorded outputs back through a :class:`PinnedToolProvider`
so **no tool actually executes** — a refund is never re-issued, an email never
re-sent. :func:`verify_replay` then compares the re-run's tool path and final
output against the packet and reports whether it reproduced.

Pure + serialisable (``to_dict`` / ``from_dict``) so packets persist alongside
DecisionRecords. Kernel leaf — extraction reuses :mod:`brain.kernel.items`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from brain.kernel.items import filter_items
from brain.kernel.trajectory_eval import extract_trajectory

__all__ = [
    "ReplayPacket",
    "PinnedToolProvider",
    "ReplayVerification",
    "capture_replay_packet",
    "verify_replay",
]


def _canonical_hash(value: Any) -> str:
    blob = json.dumps(value, sort_keys=True, default=str, ensure_ascii=True)
    return f"sha256:{hashlib.sha256(blob.encode()).hexdigest()}"


def _extract_tool_outputs(items: Any) -> dict[str, Any]:
    """Map call_id -> recorded tool output for every ToolOutputItem in *items*."""
    outputs: dict[str, Any] = {}
    for out in filter_items(list(items), kind="tool_output"):
        cid = getattr(out, "call_id", None)
        if cid:
            outputs[cid] = getattr(out, "output", None)
    return outputs


@dataclass(frozen=True)
class ReplayPacket:
    """Everything needed to reproduce one run without live side effects."""

    run_id: str
    input: str
    context_snapshot_hash: str = ""
    # call_id -> recorded tool output (what the original run observed)
    tool_outputs: dict[str, Any] = field(default_factory=dict)
    # ordered (tool_name, call_id) of the original trajectory — the path to match
    trajectory: list[tuple[str, str]] = field(default_factory=list)
    final_output: str = ""
    # release tuple in force: model / provider / pack_version / policy_bundle / ...
    versions: dict[str, str] = field(default_factory=dict)
    created_at: str = ""

    def output_hash(self) -> str:
        return _canonical_hash(self.final_output)

    def trajectory_hash(self) -> str:
        return _canonical_hash([list(t) for t in self.trajectory])

    def tool_outputs_hash(self) -> str:
        return _canonical_hash(self.tool_outputs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "input": self.input,
            "context_snapshot_hash": self.context_snapshot_hash,
            "tool_outputs": self.tool_outputs,
            "trajectory": [list(t) for t in self.trajectory],
            "final_output": self.final_output,
            "versions": self.versions,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ReplayPacket":
        return cls(
            run_id=str(data.get("run_id", "")),
            input=str(data.get("input", "")),
            context_snapshot_hash=str(data.get("context_snapshot_hash", "")),
            tool_outputs=dict(data.get("tool_outputs") or {}),
            trajectory=[tuple(t) for t in (data.get("trajectory") or [])],
            final_output=str(data.get("final_output", "")),
            versions=dict(data.get("versions") or {}),
            created_at=str(data.get("created_at", "")),
        )


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def capture_replay_packet(
    *,
    run_id: str,
    input: str,
    result: Any,
    context_snapshot_hash: str = "",
    versions: dict[str, str] | None = None,
    created_at: str | None = None,
) -> ReplayPacket:
    """Build a :class:`ReplayPacket` from a finished run.

    Pins the recorded tool outputs (by ``call_id``) and the ordered trajectory
    from *result*'s items, plus the input, context hash, and release versions.
    ``created_at`` is injectable for determinism in tests.
    """
    items = list(getattr(result, "items", []))
    tool_outputs = _extract_tool_outputs(items)

    trajectory = [(step.tool_name, step.call_id or "") for step in extract_trajectory(items)]
    final_output = "" if getattr(result, "final_output", None) is None else str(result.final_output)
    return ReplayPacket(
        run_id=run_id,
        input=input,
        context_snapshot_hash=context_snapshot_hash,
        tool_outputs=tool_outputs,
        trajectory=trajectory,
        final_output=final_output,
        versions=dict(versions or {}),
        created_at=created_at or _iso_now(),
    )


class PinnedToolProvider:
    """Serves recorded tool outputs by ``call_id`` — replay calls hit this, not the world.

    Using this as the tool callable during a replay guarantees no live side
    effect: a refund is not re-issued, an email not re-sent. A call for an
    unknown ``call_id`` raises so a divergent re-run fails loudly rather than
    silently hitting a real tool.
    """

    def __init__(self, packet: ReplayPacket) -> None:
        self._outputs = dict(packet.tool_outputs)
        self.served: list[str] = []

    def output_for(self, call_id: str) -> Any:
        if call_id not in self._outputs:
            raise KeyError(f"no pinned output for call_id {call_id!r} — replay diverged")
        self.served.append(call_id)
        return self._outputs[call_id]

    def __contains__(self, call_id: object) -> bool:
        return call_id in self._outputs


@dataclass(frozen=True)
class ReplayVerification:
    """Outcome of comparing a re-run against its packet."""

    reproduced: bool
    output_match: bool
    trajectory_match: bool
    tool_outputs_match: bool
    versions_match: bool
    reasons: list[str] = field(default_factory=list)


def verify_replay(
    packet: ReplayPacket,
    result: Any,
    *,
    versions: dict[str, str] | None = None,
) -> ReplayVerification:
    """Compare a re-run *result* against *packet*; report whether it reproduced.

    Reproduction requires the final output, the tool trajectory, **and the
    recorded tool outputs** to match the packet byte-for-byte (via canonical
    hashes). If *versions* is supplied it must equal the packet's pinned
    versions — a model/policy drift is a divergence even if the output happens
    to match.
    """
    reasons: list[str] = []

    new_output = "" if getattr(result, "final_output", None) is None else str(result.final_output)
    output_match = _canonical_hash(new_output) == packet.output_hash()
    if not output_match:
        reasons.append("final output diverged")

    new_traj = [
        (s.tool_name, s.call_id or "") for s in extract_trajectory(getattr(result, "items", []))
    ]
    trajectory_match = _canonical_hash([list(t) for t in new_traj]) == packet.trajectory_hash()
    if not trajectory_match:
        reasons.append("tool trajectory diverged")

    new_outputs = _extract_tool_outputs(getattr(result, "items", []))
    tool_outputs_match = _canonical_hash(new_outputs) == packet.tool_outputs_hash()
    if not tool_outputs_match:
        reasons.append("tool outputs diverged")

    versions_match = True
    if versions is not None and versions != packet.versions:
        versions_match = False
        reasons.append("release versions diverged")

    return ReplayVerification(
        reproduced=output_match and trajectory_match and tool_outputs_match and versions_match,
        output_match=output_match,
        trajectory_match=trajectory_match,
        tool_outputs_match=tool_outputs_match,
        versions_match=versions_match,
        reasons=reasons,
    )
