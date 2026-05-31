"""Incident response — severity matrix, kill switch, runbook.

Autonomy degradation handles *gradual* trust loss; this handles a *declared
incident*: a severity, an owner, an escalation channel, response steps, and a
kill switch that hard-stops a capability now. It closes harness-audit control
#38 ("incident response — severity matrix, owner, kill switch, escalation
channel, template").

* :class:`IncidentSeverity` — SEV0 (critical) … SEV3 (low).
* :class:`IncidentRunbook` — the severity matrix: per severity, the owner role,
  escalation channel, response-SLA, and steps. ``default_runbook()`` ships a
  sensible baseline.
* :class:`KillSwitch` — a process-local switch keyed by scope (tool id, agent,
  or ``"*"`` for everything). :meth:`KillSwitch.is_blocked` is the check a
  gateway makes before acting; engaging it is the break-glass stop.

Pure, kernel leaf (KillSwitch is in-process; back it with shared state for a
multi-process deployment).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum

__all__ = [
    "IncidentSeverity",
    "RunbookEntry",
    "IncidentRunbook",
    "Incident",
    "KillSwitch",
    "default_runbook",
]


class IncidentSeverity(IntEnum):
    SEV0 = 0  # critical — active harm / data loss; all-hands, kill-switch likely
    SEV1 = 1  # high — major degradation; page the owner
    SEV2 = 2  # moderate — contained; handle in hours
    SEV3 = 3  # low — track and fix


@dataclass(frozen=True)
class RunbookEntry:
    owner: str
    channel: str
    response_sla_min: int
    steps: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Incident:
    incident_id: str
    severity: IncidentSeverity
    title: str
    scope: str = "*"  # what's affected: tool id / agent / "*"
    owner: str = ""
    opened_at: str = ""


class IncidentRunbook:
    """The severity matrix: severity → response contract."""

    def __init__(self, matrix: dict[IncidentSeverity, RunbookEntry]) -> None:
        self._matrix = dict(matrix)

    def entry_for(self, severity: IncidentSeverity) -> RunbookEntry:
        return self._matrix[severity]

    def severities(self) -> list[IncidentSeverity]:
        return sorted(self._matrix)


def default_runbook() -> IncidentRunbook:
    """A baseline severity matrix — override per deployment."""
    return IncidentRunbook(
        {
            IncidentSeverity.SEV0: RunbookEntry(
                "on_call_lead",
                "incident-sev0",
                5,
                ["engage kill switch for the affected scope", "page on-call lead", "open war room"],
            ),
            IncidentSeverity.SEV1: RunbookEntry(
                "service_owner",
                "incident-sev1",
                15,
                ["assess blast radius", "page service owner", "consider scope kill switch"],
            ),
            IncidentSeverity.SEV2: RunbookEntry(
                "service_owner",
                "incident-sev2",
                120,
                ["file incident", "mitigate", "schedule fix"],
            ),
            IncidentSeverity.SEV3: RunbookEntry(
                "triage",
                "incident-sev3",
                1440,
                ["log", "backlog the fix"],
            ),
        }
    )


class KillSwitch:
    """A break-glass stop, keyed by scope (tool id / agent / ``"*"``).

    ``is_blocked(scope)`` is True when that scope is engaged *or* the global
    ``"*"`` switch is engaged — so a single all-stop halts everything.
    """

    def __init__(self) -> None:
        self._engaged: set[str] = set()

    def engage(self, scope: str = "*", *, reason: str = "") -> None:
        self._engaged.add(scope)

    def disengage(self, scope: str = "*") -> None:
        self._engaged.discard(scope)

    def is_engaged(self, scope: str = "*") -> bool:
        return scope in self._engaged

    def is_blocked(self, scope: str) -> bool:
        """True if *scope* is stopped, directly or by the global ``"*"`` switch."""
        return "*" in self._engaged or scope in self._engaged

    def engaged_scopes(self) -> list[str]:
        return sorted(self._engaged)
