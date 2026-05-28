"""Agent Bill of Materials and session source taxonomy.

The ABOM is the *build + invocation environment* snapshot that travels with
every signed identity claim — agent version, harness id, where the agent is
running from, how the run was invoked. Together with the
:class:`brain.agent_identity.claim.IdentityClaim` (who) and
:class:`brain.agent_identity.proof.SignedIdentityClaim` (proof), the ABOM
closes the audit loop: any actor presenting a claim can be traced back to a
specific build of a specific agent running in a specific place.

This module is intentionally tiny: pure value types, no I/O, no crypto.
The proof layer (proof.py) folds the ABOM into the signed envelope.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

__all__ = ["AgentBillOfMaterials", "SessionSource"]


class SessionSource(StrEnum):
    """How the agent run was invoked. Recorded for audit + analytics.

    Values are stable strings — they show up in audit logs and analytics
    queries downstream, so renaming one is a breaking change.
    """

    CLI = "cli"  # `sb …` command line
    MCP = "mcp"  # called via MCP server (Claude Code, Cursor, …)
    WEB = "web"  # brain/serve browser UI
    EXEC = "exec"  # `sb exec` non-interactive
    WORKFLOW = "workflow"  # automation / scheduler / launchd
    SUBAGENT = "subagent"  # spawned by another agent via handoff/agent_as_tool
    INTERNAL = "internal"  # framework-internal run (eval harness, audit, …)
    UNKNOWN = "unknown"  # source not declared by the caller


@dataclass(frozen=True)
class AgentBillOfMaterials:
    """Snapshot of agent build + invocation environment.

    Attached to every :class:`SignedIdentityClaim` so a downstream
    verifier can answer "what binary/version of which agent produced
    this claim, and from where?" without an out-of-band lookup. All
    fields are required except ``session_source`` (defaults to
    :attr:`SessionSource.UNKNOWN`) and ``host_fingerprint`` (opt-in;
    callers that want to bind a claim to a specific host pass an
    opaque hash, callers that don't leave it None).

    Frozen + dataclass → hashable + safe to share across threads.
    """

    agent_version: str  # SemVer of the agent definition (e.g. "1.4.2")
    agent_harness_id: str  # e.g. "sb-kernel-runtime/22"
    running_location: str  # "local" | "vercel:fra1" | "k8s:gke-prod" | …
    session_source: SessionSource = SessionSource.UNKNOWN
    host_fingerprint: str | None = None  # opaque hash; opt-in

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready serialisation. ``session_source`` becomes its string value."""

        data = asdict(self)
        data["session_source"] = self.session_source.value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentBillOfMaterials":
        """Reconstruct an ABOM from its ``to_dict`` form. Unknown source → UNKNOWN."""

        source_raw = data.get("session_source", SessionSource.UNKNOWN.value)
        try:
            source = SessionSource(source_raw)
        except ValueError:
            source = SessionSource.UNKNOWN
        return cls(
            agent_version=str(data["agent_version"]),
            agent_harness_id=str(data["agent_harness_id"]),
            running_location=str(data["running_location"]),
            session_source=source,
            host_fingerprint=data.get("host_fingerprint"),
        )
