"""The outcome contract — the shape every Outcome Factory item must take.

The whole point of this module is to make weak output *unrepresentable*. An
:class:`Outcome` cannot exist without a ``why_now``, ``evidence``, a
``next_step``, and an explicit ``risk`` — the fields that separate a decision
from a summary. Mining code that cannot fill them should not emit the item.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Literal

# Lifecycle: every mined item starts ``proposed``; a human moves it forward.
# ``rejected`` and ``parked`` are first-class so the ledger learns what was
# *deliberately* not done, not just what is pending.
OutcomeStatus = Literal["proposed", "accepted", "shipped", "rejected", "parked"]

# Outcome categories bias toward the operator's actual leverage points:
# publishable assets, executive decisions, repo hardening, and closing real
# commitments.
OutcomeCategory = Literal[
    "follow_up",  # an open commitment with a ready or near-ready deliverable
    "decision_memo",  # a pending decision that needs a crisp memo to unblock
    "distribution",  # published/draft content that should become a campaign
    "canonical_artifact",  # a repeated theme that deserves one durable asset
    "repo_improvement",  # README / docs / demo / issue hardening
    "meeting_brief",  # an upcoming meeting that needs a prep pack
    "synthesis",  # many notes, no output — needs a synthesis
    "diagnosis",  # a recurring frustration / system gap to diagnose
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class Evidence:
    """One grounded reason the outcome was proposed. Prevents hallucination."""

    ref: str  # a vault path, note id, or signal name — must be checkable
    detail: str  # one human-readable line of what the evidence says


@dataclass(slots=True)
class Artifact:
    """A first draft the factory produced so the outcome is act-on-able now."""

    kind: str  # "email" | "linkedin_post" | "decision_memo" | "outline" | ...
    title: str
    body: str
    path: str = ""  # set once written to vault/disk


@dataclass(slots=True)
class ScoreComponents:
    """The leverage model. Composite biases toward high-value, low-effort work.

    Each component is on a 0–5 scale. The composite intentionally *subtracts*
    effort and risk so a brilliant-but-expensive idea ranks below a strong,
    cheap, time-critical one — which is what makes the board actionable today.
    """

    strategic_value: float = 0.0
    reusability: float = 0.0
    time_sensitivity: float = 0.0
    evidence_strength: float = 0.0
    distribution_potential: float = 0.0
    execution_effort: float = 0.0
    risk: float = 0.0

    @property
    def composite(self) -> float:
        return round(
            self.strategic_value
            + self.reusability
            + self.time_sensitivity
            + self.evidence_strength
            + self.distribution_potential
            - self.execution_effort
            - self.risk,
            3,
        )


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


@dataclass(slots=True)
class Outcome:
    """A ranked, evidence-backed, act-on-able unit of leverage."""

    title: str
    category: OutcomeCategory
    why_now: str
    suggested_action: str
    next_step: str
    # ``source_key`` makes re-mining *idempotent*: the same underlying signal
    # updates the existing row instead of spawning a duplicate. This is what
    # lets the board compound across days instead of repeating itself.
    source_key: str
    expected_value: str = ""
    success_metric: str = ""
    risk: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    artifacts: list[Artifact] = field(default_factory=list)
    scores: ScoreComponents = field(default_factory=ScoreComponents)
    status: OutcomeStatus = "proposed"
    outcome_id: str = ""
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)

    def __post_init__(self) -> None:
        if not self.outcome_id:
            self.outcome_id = self.make_id(self.source_key)

    @staticmethod
    def make_id(source_key: str) -> str:
        digest = hashlib.sha1(source_key.encode("utf-8")).hexdigest()[:10]
        return f"out_{digest}"

    @property
    def score(self) -> float:
        return self.scores.composite

    def to_dict(self) -> dict:
        d = asdict(self)
        d["score"] = self.score
        return d
