"""Release tuple — the full versioned bundle that defines a shipped agent.

Reproducibility and rollback need *every* dimension of a release pinned, not just
the model. This captures the complete tuple — prompt, model, provider, policy
bundle, tools, context pack, eval suite, memory — as one fingerprinted artifact.
It closes harness-audit control #35 ("release tuple — versioned bundle: prompt,
model, policy, tools, context, eval, memory") and gives
:class:`~brain.kernel.replay.ReplayPacket` a typed ``versions`` value.

:meth:`ReleaseTuple.fingerprint` is a stable hash of the whole tuple (two
releases are the same iff their fingerprints match); :meth:`ReleaseTuple.diff`
names exactly which dimensions changed between two releases — the answer to "what
shipped?" during an incident.

Pure, kernel leaf.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

__all__ = ["ReleaseTuple"]


@dataclass(frozen=True)
class ReleaseTuple:
    """A complete, versioned release bundle. Empty string = "unspecified"."""

    prompt_version: str = ""
    model: str = ""
    provider: str = ""
    policy_bundle: str = ""
    tools_version: str = ""
    context_pack_version: str = ""
    eval_suite_version: str = ""
    memory_version: str = ""

    def as_versions(self) -> dict[str, str]:
        """Plain dict, suitable for ``ReplayPacket.versions``."""
        return {k: v for k, v in asdict(self).items()}

    def fingerprint(self) -> str:
        payload = json.dumps(self.as_versions(), sort_keys=True)
        return f"sha256:{hashlib.sha256(payload.encode()).hexdigest()}"

    def diff(self, other: "ReleaseTuple") -> dict[str, tuple[str, str]]:
        """Return ``{dimension: (this, other)}`` for every dimension that differs."""
        a, b = self.as_versions(), other.as_versions()
        return {k: (a[k], b[k]) for k in a if a[k] != b[k]}

    def is_same_release(self, other: "ReleaseTuple") -> bool:
        return self.fingerprint() == other.fingerprint()

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> "ReleaseTuple":
        fields = {
            "prompt_version",
            "model",
            "provider",
            "policy_bundle",
            "tools_version",
            "context_pack_version",
            "eval_suite_version",
            "memory_version",
        }
        return cls(**{k: str(v) for k, v in data.items() if k in fields})
