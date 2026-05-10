"""Director utilities for bounded sub-agent orchestration."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from brain.agent.subagent import SubAgentConfig, SubAgentRegistry


@dataclass(frozen=True)
class OrchestratedSubAgent:
    """One child assignment owned by a parent director."""

    role: str
    config: SubAgentConfig


@dataclass
class OrchestratedTeamResult:
    """Result envelope for a coordinated set of child runs."""

    objective: str
    status: str
    team: dict[str, dict[str, Any]] = field(default_factory=dict)
    outputs: dict[str, str] = field(default_factory=dict)
    merged_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective": self.objective,
            "status": self.status,
            "team": self.team,
            "merged_summary": self.merged_summary,
        }


class SubAgentOrchestrator:
    """Spawn, supervise, and synthesize a bounded set of child agents."""

    def __init__(
        self,
        *,
        registry: SubAgentRegistry,
        harness_factory: Callable[[SubAgentConfig], Any],
    ) -> None:
        self._registry = registry
        self._harness_factory = harness_factory

    def run_parallel(
        self,
        *,
        objective: str,
        children: list[OrchestratedSubAgent],
        wait_timeout_s: int = 180,
        deadline_monotonic: float | None = None,
        output_limit: int = 3000,
    ) -> OrchestratedTeamResult:
        """Run independent children and return normalized lifecycle payloads."""

        deadline = deadline_monotonic or (time.monotonic() + max(1, int(wait_timeout_s)))
        team: dict[str, dict[str, Any]] = {}
        outputs: dict[str, str] = {}
        spawned_configs: dict[str, SubAgentConfig] = {}

        for child in children:
            try:
                handle = self._registry.spawn(child.config, self._harness_factory)
                spawned_config = getattr(handle, "config", child.config)
                spawned_configs[child.role] = spawned_config
                team[child.role] = {
                    "agent_id": handle.agent_id,
                    "status": handle.status.value,
                    "agent_type": spawned_config.agent_type,
                    "work_definition": dict(spawned_config.work_definition),
                }
            except Exception as exc:
                team[child.role] = {
                    "status": "failed",
                    "agent_type": child.config.agent_type,
                    "error": str(exc),
                    "work_definition": dict(child.config.work_definition),
                }

        for child in children:
            agent_id = team.get(child.role, {}).get("agent_id")
            if not agent_id:
                continue
            config = spawned_configs.get(child.role, child.config)
            result = self._wait_result(agent_id, deadline=deadline)
            result["agent_type"] = config.agent_type
            result["work_definition"] = dict(config.work_definition)
            output = _short_output(result.get("output"), limit=output_limit)
            if output:
                outputs[child.role] = output
                result["output"] = output
            team[child.role].update(result)

        return OrchestratedTeamResult(
            objective=objective,
            status=_overall_status(team),
            team=team,
            outputs=outputs,
            merged_summary=_merged_summary(outputs),
        )

    def _wait_result(self, agent_id: str, *, deadline: float) -> dict[str, Any]:
        timeout = max(0.0, deadline - time.monotonic())
        if timeout <= 0:
            return {
                "agent_id": agent_id,
                "status": "failed",
                "error": "Timed out while waiting for team completion",
            }
        try:
            return self._registry.wait(agent_id, timeout=timeout).to_dict()
        except Exception as exc:
            return {"agent_id": agent_id, "status": "failed", "error": str(exc)}


def _short_output(output: Any, *, limit: int) -> str | None:
    if output is None:
        return None
    value = str(output).strip()
    if not value:
        return None
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + "\n...[truncated]"


def _overall_status(team: dict[str, dict[str, Any]]) -> str:
    statuses = [str(details.get("status", "failed")) for details in team.values()]
    if statuses and all(status == "completed" for status in statuses):
        return "completed"
    if any(status == "completed" for status in statuses):
        return "partial"
    return "failed"


def _merged_summary(outputs: dict[str, str]) -> str:
    sections = []
    for role, output in outputs.items():
        title = role.replace("_", " ").title()
        sections.append(f"{title}:\n{output}")
    return "\n\n".join(sections).strip()
