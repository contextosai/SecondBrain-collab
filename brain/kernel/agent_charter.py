"""Agent charter — a versioned, governed statement of what an agent may do.

An :class:`~brain.kernel.agent_definition.AgentDefinition` bundles *how* an agent
runs (instructions, tools, hooks). A charter declares *what it is allowed to be
used for*: its purpose, owner, and the intents it may and may not serve. It
closes harness-audit control #1 ("agent charter — versioned AgentSpec with
purpose, owner, allowed/denied intents").

The charter is the authority boundary checked *before* work begins:
:meth:`AgentCharter.permits` answers "may this agent serve this intent?" with a
deny-wins rule (an explicit denial always beats an allow), an optional
allow-list (empty = allow anything not denied), and ``*`` wildcards. Versioned +
fingerprinted so a charter change is an auditable event.

Pure, dependency-free (kernel leaf).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

__all__ = ["AgentCharter", "CharterDecision"]


@dataclass(frozen=True)
class CharterDecision:
    """Outcome of an :meth:`AgentCharter.permits` check."""

    permitted: bool
    reason: str = ""


def _matches(intent: str, patterns: list[str]) -> bool:
    """True if *intent* matches any pattern (exact, or ``prefix.*`` / ``*`` wildcard)."""
    for p in patterns:
        if p == "*" or p == intent:
            return True
        if p.endswith(".*") and intent.startswith(p[:-1]):  # "support.*" matches "support.x"
            return True
    return False


@dataclass(frozen=True)
class AgentCharter:
    """A versioned declaration of an agent's purpose and intent authority.

    ``allowed_intents`` empty means "anything not explicitly denied". Denials
    always win. Intent ids may be matched exactly, by ``prefix.*``, or ``*``.
    """

    agent_name: str
    version: str = "1.0.0"
    owner: str = ""
    purpose: str = ""
    allowed_intents: list[str] = field(default_factory=list)
    denied_intents: list[str] = field(default_factory=list)

    def permits(self, intent: str) -> CharterDecision:
        if _matches(intent, self.denied_intents):
            return CharterDecision(False, f"intent {intent!r} is explicitly denied by charter")
        if self.allowed_intents and not _matches(intent, self.allowed_intents):
            return CharterDecision(False, f"intent {intent!r} not in charter allow-list")
        return CharterDecision(True, "")

    def fingerprint(self) -> str:
        payload = json.dumps(
            {
                "agent_name": self.agent_name,
                "version": self.version,
                "owner": self.owner,
                "purpose": self.purpose,
                "allowed_intents": sorted(self.allowed_intents),
                "denied_intents": sorted(self.denied_intents),
            },
            sort_keys=True,
        )
        return f"sha256:{hashlib.sha256(payload.encode()).hexdigest()}"

    @classmethod
    def from_dict(cls, data: dict) -> "AgentCharter":
        return cls(
            agent_name=str(data.get("agent_name") or data.get("name", "")),
            version=str(data.get("version", "1.0.0")),
            owner=str(data.get("owner", "")),
            purpose=str(data.get("purpose", "")),
            allowed_intents=[str(i) for i in (data.get("allowed_intents") or [])],
            denied_intents=[str(i) for i in (data.get("denied_intents") or [])],
        )
