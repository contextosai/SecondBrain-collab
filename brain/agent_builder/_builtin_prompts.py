"""Hand-authored prompt packs for built-in SecondBrain agents.

Each entry maps a builtin agent ID → {"system": str, "instructions": str}.
These are written to disk by seed.py as:
  <state_dir>/agents/<agent_id>/prompts/system.md
  <state_dir>/agents/<agent_id>/prompts/instructions.md

Prompts are loaded from versioned YAML specs under brain/prompts/specs/agents/.
"""

from __future__ import annotations

from brain.agent_builder.catalog import iter_builtin_agent_definitions
from brain.prompts import PromptStore as _PromptStore

_STORE = _PromptStore(allow_overrides=False)

# Map from agent-id (hyphen-separated, used by seed.py) to prompt-id (dot-separated).
_AGENT_PROMPT_IDS: dict[str, str] = {
    # Harness profiles
    "agent-builtin-default": "agents.builtin.default",
    "agent-builtin-research": "agents.builtin.research",
    "agent-builtin-fast": "agents.builtin.fast",
    "agent-builtin-planner": "agents.builtin.planner",
    "agent-builtin-critic": "agents.builtin.critic",
    "agent-builtin-coder": "agents.builtin.coder",
    "agent-builtin-pm": "agents.builtin.pm",
    "agent-builtin-researcher": "agents.builtin.researcher",
    "agent-builtin-workflow": "agents.builtin.workflow",
    "agent-builtin-travel": "agents.builtin.travel_harness",
    # Travel sub-agents
    "agent-builtin-travel-coordinator": "agents.builtin.travel_coordinator",
    "agent-builtin-travel-intent-analyzer": "agents.builtin.travel_intent_analyzer",
    "agent-builtin-travel-flight-researcher": "agents.builtin.travel_flight_researcher",
    "agent-builtin-travel-hotel-researcher": "agents.builtin.travel_hotel_researcher",
    "agent-builtin-travel-route-researcher": "agents.builtin.travel_route_researcher",
    "agent-builtin-travel-plan-combiner": "agents.builtin.travel_plan_combiner",
    "agent-builtin-travel-risk-assessor": "agents.builtin.travel_risk_assessor",
    "agent-builtin-travel-budget-optimizer": "agents.builtin.travel_budget_optimizer",
    "agent-builtin-travel-itinerary-designer": "agents.builtin.travel_itinerary_designer",
    "agent-builtin-travel-policy-advisor": "agents.builtin.travel_policy_advisor",
    "agent-builtin-travel-disruption-recovery": "agents.builtin.travel_disruption_recovery",
    "agent-builtin-travel-destination-discoverer": "agents.builtin.travel_destination_discoverer",
    "agent-builtin-travel-synthesizer": "agents.builtin.travel_synthesizer",
    "agent-builtin-travel-web-verifier": "agents.builtin.travel_web_verifier",
    # Meeting sub-agents
    "agent-builtin-meeting-orchestrator": "agents.builtin.meeting_orchestrator",
    "agent-builtin-meeting-extractor": "agents.builtin.meeting_extractor",
    "agent-builtin-meeting-verifier": "agents.builtin.meeting_verifier",
    "agent-builtin-meeting-planner": "agents.builtin.meeting_planner",
    "agent-builtin-meeting-notifier": "agents.builtin.meeting_notifier",
}
_AGENT_PROMPT_IDS.update(
    {definition.agent_id: definition.prompt_id for definition in iter_builtin_agent_definitions()}
)


def _load_builtin_prompts() -> dict[str, dict[str, str]]:
    """Load all builtin agent prompts from YAML specs."""
    result: dict[str, dict[str, str]] = {}
    for agent_id, prompt_id in _AGENT_PROMPT_IDS.items():
        try:
            spec = _STORE.resolve(prompt_id)
            msgs = spec.messages or []
            result[agent_id] = {
                "system": msgs[0].content if len(msgs) > 0 else "",
                "instructions": msgs[1].content if len(msgs) > 1 else "",
            }
        except Exception:
            pass  # Skip agents whose YAML is missing
    return result


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

PROMPTS: dict[str, dict[str, str]] = _load_builtin_prompts()
