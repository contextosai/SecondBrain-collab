"""Declarative trigger model + multi-target build-plan compiler.

The existing routine templates (``brain/routines/templates/``) describe
*what* an automation does and *when* it fires, but in plain markdown. This
module adds a strongly-typed declarative layer above them so callers can:

* describe the trigger surface of an agent / routine in code (or load from
  YAML / TOML / frontmatter) using :class:`TriggerSpec`
* validate trigger config without running anything
* compile a :class:`BuildPlan` for a target runtime
  (:class:`BuildTarget`) — ``local``, ``docker``, ``serverless``,
  ``github_action`` — that downstream tooling can render into actual
  artifacts (Dockerfile, GitHub Actions YAML, cron entry, etc.)

This module deliberately stops short of *generating* artifacts: it produces
the structured plan and lets callers (CI pipelines, deploy scripts, the
``sb routines`` CLI) decide how to render. That keeps the model pure,
trivially testable, and reusable across deploy backends.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


__all__ = [
    "TriggerKind",
    "TriggerSpec",
    "TriggerRegistry",
    "TriggerValidationError",
    "BuildTarget",
    "BuildArtifact",
    "BuildPlan",
    "build_plan",
]


# ---------------------------------------------------------------------------
# TriggerKind
# ---------------------------------------------------------------------------


class TriggerKind(str, Enum):
    """How an agent/routine is invoked."""

    SCHEDULE = "schedule"  # cron-style time-based
    WEBHOOK = "webhook"  # HTTP POST endpoint
    CLI = "cli"  # local CLI invocation
    GITHUB_EVENT = "github_event"  # PR opened, issue, push, etc.
    INBOUND = "inbound"  # ingest channel (e.g. /inbound/ingest)
    MANUAL = "manual"  # explicit user action only


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class TriggerValidationError(ValueError):
    """Raised when a TriggerSpec is missing required config for its kind."""


# ---------------------------------------------------------------------------
# TriggerSpec
# ---------------------------------------------------------------------------


_REQUIRED_CONFIG: dict[TriggerKind, tuple[str, ...]] = {
    TriggerKind.SCHEDULE: ("cron",),
    TriggerKind.WEBHOOK: ("path",),
    TriggerKind.CLI: ("command",),
    TriggerKind.GITHUB_EVENT: ("event",),
    TriggerKind.INBOUND: ("channel",),
    TriggerKind.MANUAL: (),
}


@dataclass(frozen=True)
class TriggerSpec:
    """Declarative description of one way an agent/routine can fire.

    The ``config`` mapping is kind-specific:

    * SCHEDULE: ``{"cron": "0 2 * * *", "timezone": "UTC"}``
    * WEBHOOK: ``{"path": "/inbound/alert", "method": "POST", "auth": "bearer"}``
    * CLI: ``{"command": "sb routines run weekly-review"}``
    * GITHUB_EVENT: ``{"event": "pull_request", "action": "opened"}``
    * INBOUND: ``{"channel": "ingest"}``
    * MANUAL: ``{}``
    """

    kind: TriggerKind
    name: str
    config: Mapping[str, Any] = field(default_factory=dict)
    description: str = ""
    enabled: bool = True

    def __post_init__(self) -> None:
        if not self.name:
            raise TriggerValidationError("trigger name must be non-empty")
        required = _REQUIRED_CONFIG[self.kind]
        missing = [k for k in required if k not in self.config or self.config[k] in (None, "")]
        if missing:
            raise TriggerValidationError(
                f"trigger {self.name!r} ({self.kind.value}) missing required config: {missing}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "name": self.name,
            "config": dict(self.config),
            "description": self.description,
            "enabled": self.enabled,
        }


# ---------------------------------------------------------------------------
# TriggerRegistry
# ---------------------------------------------------------------------------


class TriggerRegistry:
    """Container for a routine/agent's triggers, keyed by name.

    Names must be unique. Disabled triggers stay in the registry but are
    excluded from the default ``active()`` view.
    """

    def __init__(self, *initial: TriggerSpec) -> None:
        self._by_name: dict[str, TriggerSpec] = {}
        for spec in initial:
            self.add(spec)

    def add(self, spec: TriggerSpec) -> None:
        if spec.name in self._by_name:
            raise TriggerValidationError(f"duplicate trigger name: {spec.name!r}")
        self._by_name[spec.name] = spec

    def remove(self, name: str) -> None:
        self._by_name.pop(name, None)

    def get(self, name: str) -> TriggerSpec | None:
        return self._by_name.get(name)

    def all(self) -> list[TriggerSpec]:
        return list(self._by_name.values())

    def active(self) -> list[TriggerSpec]:
        return [spec for spec in self._by_name.values() if spec.enabled]

    def by_kind(self, kind: TriggerKind, *, only_active: bool = True) -> list[TriggerSpec]:
        pool = self.active() if only_active else self.all()
        return [spec for spec in pool if spec.kind is kind]

    def __len__(self) -> int:
        return len(self._by_name)

    def __iter__(self):
        return iter(self._by_name.values())


# ---------------------------------------------------------------------------
# Build targets
# ---------------------------------------------------------------------------


class BuildTarget(str, Enum):
    """Where the agent/routine will execute."""

    LOCAL = "local"
    DOCKER = "docker"
    SERVERLESS = "serverless"
    GITHUB_ACTION = "github_action"


# Which trigger kinds each target can handle.
_SUPPORTED: dict[BuildTarget, frozenset[TriggerKind]] = {
    BuildTarget.LOCAL: frozenset(
        {
            TriggerKind.SCHEDULE,
            TriggerKind.CLI,
            TriggerKind.MANUAL,
            TriggerKind.INBOUND,
        }
    ),
    BuildTarget.DOCKER: frozenset(
        {
            TriggerKind.SCHEDULE,
            TriggerKind.WEBHOOK,
            TriggerKind.CLI,
            TriggerKind.MANUAL,
            TriggerKind.INBOUND,
        }
    ),
    BuildTarget.SERVERLESS: frozenset(
        {
            TriggerKind.WEBHOOK,
            TriggerKind.SCHEDULE,
        }
    ),
    BuildTarget.GITHUB_ACTION: frozenset(
        {
            TriggerKind.SCHEDULE,
            TriggerKind.GITHUB_EVENT,
            TriggerKind.MANUAL,
        }
    ),
}


@dataclass(frozen=True)
class BuildArtifact:
    """Description of one artifact the build process should emit.

    ``kind`` is target-specific (``cron_entry``, ``http_route``,
    ``workflow_step``, ``cli_entry``, etc.). ``payload`` is the structured
    config that the renderer will turn into the final file/string.
    """

    kind: str
    name: str
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class BuildPlan:
    """Compiled plan for one ``BuildTarget`` over a set of triggers."""

    target: BuildTarget
    artifacts: list[BuildArtifact]
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (trigger_name, reason)
    runtime_hints: Mapping[str, Any] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return not self.artifacts

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target.value,
            "artifacts": [
                {"kind": a.kind, "name": a.name, "payload": dict(a.payload)} for a in self.artifacts
            ],
            "skipped": [{"trigger": name, "reason": reason} for name, reason in self.skipped],
            "runtime_hints": dict(self.runtime_hints),
        }


# ---------------------------------------------------------------------------
# Compilation
# ---------------------------------------------------------------------------


def _artifact_for(spec: TriggerSpec, target: BuildTarget) -> BuildArtifact:
    """Build a target-shaped artifact for *spec*."""
    cfg = dict(spec.config)
    if spec.kind is TriggerKind.SCHEDULE:
        if target is BuildTarget.GITHUB_ACTION:
            return BuildArtifact(
                kind="workflow_schedule",
                name=spec.name,
                payload={"cron": cfg["cron"], "description": spec.description},
            )
        return BuildArtifact(
            kind="cron_entry",
            name=spec.name,
            payload={
                "cron": cfg["cron"],
                "timezone": cfg.get("timezone", "UTC"),
                "description": spec.description,
            },
        )
    if spec.kind is TriggerKind.WEBHOOK:
        return BuildArtifact(
            kind="http_route",
            name=spec.name,
            payload={
                "path": cfg["path"],
                "method": cfg.get("method", "POST"),
                "auth": cfg.get("auth", "bearer"),
                "description": spec.description,
            },
        )
    if spec.kind is TriggerKind.CLI:
        return BuildArtifact(
            kind="cli_entry",
            name=spec.name,
            payload={"command": cfg["command"], "description": spec.description},
        )
    if spec.kind is TriggerKind.GITHUB_EVENT:
        return BuildArtifact(
            kind="workflow_event",
            name=spec.name,
            payload={
                "event": cfg["event"],
                "action": cfg.get("action"),
                "description": spec.description,
            },
        )
    if spec.kind is TriggerKind.INBOUND:
        return BuildArtifact(
            kind="inbound_channel",
            name=spec.name,
            payload={
                "channel": cfg["channel"],
                "description": spec.description,
            },
        )
    return BuildArtifact(
        kind="manual",
        name=spec.name,
        payload={"description": spec.description},
    )


def build_plan(
    triggers: TriggerRegistry | list[TriggerSpec],
    target: BuildTarget,
    *,
    runtime_hints: Mapping[str, Any] | None = None,
) -> BuildPlan:
    """Compile *triggers* into a :class:`BuildPlan` for the requested *target*.

    Disabled triggers and triggers whose ``kind`` isn't supported by the
    target are recorded in :attr:`BuildPlan.skipped` rather than dropped
    silently — callers can surface the rationale to the user.
    """
    if isinstance(triggers, TriggerRegistry):
        specs = triggers.all()
    else:
        specs = list(triggers)
    supported = _SUPPORTED[target]
    artifacts: list[BuildArtifact] = []
    skipped: list[tuple[str, str]] = []
    for spec in specs:
        if not spec.enabled:
            skipped.append((spec.name, "disabled"))
            continue
        if spec.kind not in supported:
            skipped.append((spec.name, f"{spec.kind.value} not supported by target {target.value}"))
            continue
        artifacts.append(_artifact_for(spec, target))
    return BuildPlan(
        target=target,
        artifacts=artifacts,
        skipped=skipped,
        runtime_hints=dict(runtime_hints or {}),
    )
