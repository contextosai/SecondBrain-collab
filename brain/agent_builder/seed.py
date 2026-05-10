"""Seed built-in agents into the AgentBuilder registry on first init."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.config import Settings

SEED_VERSION = "3"
_STAMP_FILENAME = f".builtin_agents_seeded_v{SEED_VERSION}"

# Maps agent profile think_level → RuntimeSpec.token_budget
_THINK_TO_BUDGET: dict[str, int | None] = {
    "off": None,
    "low": 500,
    "medium": 2000,
    "high": 5000,
}

# Canonical display names per harness profile key
_PROFILE_NAMES: dict[str, str] = {
    "default": "DefaultAgent",
    "research": "ResearchAgent",
    "fast": "FastAgent",
    "planner": "PlannerAgent",
    "critic": "CriticAgent",
    "coder": "CoderAgent",
    "pm": "PMAgent",
    "researcher": "ResearcherAgent",
    "workflow": "WorkflowAgent",
    "travel": "TravelHarnessAgent",
}

# Declared intents per harness profile
_PROFILE_INTENTS: dict[str, list[str]] = {
    "default": ["general_assistance", "answer_question"],
    "research": ["research", "deep_research", "synthesize"],
    "fast": ["quick_answer", "fast_lookup"],
    "planner": ["plan", "decompose", "strategize"],
    "critic": ["review", "critique", "risk_check"],
    "coder": ["code_generation", "refactor", "debug"],
    "pm": ["project_management", "track_tasks"],
    "researcher": ["web_research", "fact_check"],
    "workflow": ["automate_workflow", "schedule_task"],
    "travel": ["travel_harness"],
}


def _stamp_path(state_dir: Path) -> Path:
    return state_dir / _STAMP_FILENAME


def is_seeded(state_dir: Path) -> bool:
    return _stamp_path(state_dir).exists()


def seed_builtin_agents(settings: "Settings", *, force: bool = False) -> int:
    """Register all built-in agents with their prompt packs.

    Returns the count of agents seeded (0 if already done and force=False).
    Never raises — callers are expected to wrap in try/except if needed.
    """
    state_dir = Path(settings.paths.state_dir)
    if not force and is_seeded(state_dir):
        return 0

    from brain.agent_builder.registry import AgentRegistry

    agents_dir = state_dir / "agents"
    registry = AgentRegistry.from_settings(settings)
    manifests = _build_all_manifests(settings)

    for manifest in manifests:
        prompt_pack = _write_prompt_pack(manifest, agents_dir, force=force)
        if prompt_pack is not None:
            # Reflect prompt file paths into the manifest so registry-info shows them
            manifest = manifest.model_copy(
                update={
                    "prompts": manifest.prompts.model_copy(
                        update={
                            "files": manifest.prompts.files.model_copy(
                                update={
                                    "system": prompt_pack.system_path,
                                    "instructions": prompt_pack.instructions_path,
                                }
                            )
                        }
                    )
                }
            )
        registry.register_agent(manifest, prompt_pack=prompt_pack)

    _stamp_path(state_dir).touch()
    return len(manifests)


# ---------------------------------------------------------------------------
# Prompt pack writer
# ---------------------------------------------------------------------------


def _write_prompt_pack(manifest: Any, agents_dir: Path, *, force: bool = False) -> Any | None:
    """Write prompt files for a built-in agent and return a PromptPackManifest.

    Skips agents with no entry in _builtin_prompts.PROMPTS.
    Skips individual files that already exist unless force=True.
    Returns None if no prompts are defined for this agent.
    """
    from brain.agent_builder._builtin_prompts import PROMPTS
    from brain.agent_builder.models import PromptPackManifest

    prompts = PROMPTS.get(manifest.id)
    if not prompts:
        return None

    agent_dir = agents_dir / manifest.id
    prompts_dir = agent_dir / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)

    system_path: str | None = None
    instructions_path: str | None = None

    if "system" in prompts:
        dest = prompts_dir / "system.md"
        if force or not dest.exists():
            dest.write_text(prompts["system"], encoding="utf-8")
        system_path = "prompts/system.md"

    if "instructions" in prompts:
        dest = prompts_dir / "instructions.md"
        if force or not dest.exists():
            dest.write_text(prompts["instructions"], encoding="utf-8")
        instructions_path = "prompts/instructions.md"

    return PromptPackManifest(
        pack_id=manifest.prompts.pack_id,
        agent_id=manifest.id,
        version=manifest.version,
        system_path=system_path,
        instructions_path=instructions_path,
    )


# ---------------------------------------------------------------------------
# Manifest builders
# ---------------------------------------------------------------------------


def _build_all_manifests(settings: "Settings") -> list[Any]:
    manifests: list[Any] = []
    manifests.extend(_build_harness_profiles(settings))
    manifests.extend(_build_catalog_agents())
    manifests.extend(_build_travel_agents())
    manifests.extend(_build_meeting_agents())
    return manifests


def _build_catalog_agents() -> list[Any]:
    """Build deterministic template-runtime manifests for the advisory catalog."""
    from brain.agent_builder.catalog import (
        build_builtin_agent_manifest,
        iter_builtin_agent_definitions,
    )

    return [
        build_builtin_agent_manifest(definition) for definition in iter_builtin_agent_definitions()
    ]


def _build_harness_profiles(settings: "Settings") -> list[Any]:
    """Build one AgentManifest per entry in agent_profiles.yaml."""
    from brain.agent_builder.models import AgentManifest, CapabilitiesSpec, RuntimeSpec

    manifests: list[AgentManifest] = []

    # Read profiles from settings (already parsed from YAML)
    profiles: dict[str, Any] = {}
    try:
        profiles = dict(settings.agents.profiles)
    except Exception:
        pass

    for profile_key, profile in profiles.items():
        builtin_id = f"agent-builtin-{profile_key}"
        name = _PROFILE_NAMES.get(profile_key, f"{profile_key.title()}Agent")
        intents = _PROFILE_INTENTS.get(profile_key, [])

        think_level = getattr(profile, "think_level", "off") or "off"
        token_budget = _THINK_TO_BUDGET.get(think_level)
        timeout_s = getattr(profile, "timeout_s", 60) or 60
        description = getattr(profile, "description", "") or ""

        manifest = AgentManifest(
            id=builtin_id,
            name=name,
            description=description,
            entrypoint="brain.agent_profiles.AgentHarness",
            runtime=RuntimeSpec(
                token_budget=token_budget,
                timeout_s=timeout_s,
            ),
            capabilities=CapabilitiesSpec(
                intents=intents,
                tags=["builtin", "harness", profile_key],
            ),
        )
        manifests.append(manifest)

    return manifests


def _build_travel_agents() -> list[Any]:
    """Build manifests for the CognitiveTravelCoordinator + 13 sub-agents."""
    from brain.agent_builder.models import (
        AgentManifest,
        AgentRef,
        CapabilitiesSpec,
        RuntimeSpec,
        SubagentsSpec,
    )

    # (builtin_id_suffix, name, intents, role, when_to_call)
    _SUB_AGENT_DEFS = [
        (
            "intent-analyzer",
            "IntentAnalyzerAgent",
            ["analyze_travel_intent"],
            "Intent analysis",
            "First step: parse and classify user travel intent",
        ),
        (
            "flight-researcher",
            "FlightResearchAgent",
            ["search_flights", "rank_flights"],
            "Flight search",
            "When flights need to be searched or ranked",
        ),
        (
            "hotel-researcher",
            "HotelResearchAgent",
            ["search_hotels", "rank_hotels"],
            "Hotel search",
            "When hotels need to be searched or ranked",
        ),
        (
            "route-researcher",
            "RouteResearchAgent",
            ["research_route", "find_stopovers"],
            "Route research",
            "When route planning or stopovers need investigation",
        ),
        (
            "plan-combiner",
            "PlanCombinerAgent",
            ["combine_travel_plans"],
            "Plan combination",
            "After individual components are researched, combine into one plan",
        ),
        (
            "risk-assessor",
            "RiskAssessmentAgent",
            ["assess_travel_risk"],
            "Risk assessment",
            "When travel risks (safety, visa, weather) need evaluation",
        ),
        (
            "budget-optimizer",
            "BudgetOptimizerAgent",
            ["optimize_travel_budget"],
            "Budget optimization",
            "When costs need to be balanced across trip components",
        ),
        (
            "itinerary-designer",
            "ItineraryDesignerAgent",
            ["design_itinerary"],
            "Itinerary design",
            "When a day-by-day itinerary needs to be created",
        ),
        (
            "policy-advisor",
            "PolicyAdvisorAgent",
            ["travel_policy_advice", "visa_guidance"],
            "Policy & visa advice",
            "When visa, entry requirements, or travel policies need clarification",
        ),
        (
            "disruption-recovery",
            "DisruptionRecoveryAgent",
            ["handle_disruption", "rebook_travel"],
            "Disruption recovery",
            "When flights are cancelled or travel plans need rebooking",
        ),
        (
            "destination-discoverer",
            "DestinationDiscoveryAgent",
            ["discover_destinations"],
            "Destination discovery",
            "When the user wants destination recommendations",
        ),
        (
            "synthesizer",
            "SynthesisAgent",
            ["synthesize_travel_summary"],
            "Summary synthesis",
            "Final step: synthesize all research into a coherent travel summary",
        ),
        (
            "web-verifier",
            "WebVerificationAgent",
            ["verify_travel_prices"],
            "Price verification",
            "When prices or availability need web-based verification",
        ),
    ]

    sub_agent_manifests: list[AgentManifest] = []
    child_refs: list[AgentRef] = []

    for slug, name, intents, role, when_to_call in _SUB_AGENT_DEFS:
        builtin_id = f"agent-builtin-travel-{slug}"
        child_refs.append(AgentRef(agent_id=builtin_id, role=role, when_to_call=when_to_call))
        sub_agent_manifests.append(
            AgentManifest(
                id=builtin_id,
                name=name,
                description=f"Travel sub-agent: {role}",
                entrypoint=f"brain.travel.agents.{name}",
                runtime=RuntimeSpec(token_budget=2000, timeout_s=120),
                capabilities=CapabilitiesSpec(
                    intents=intents,
                    tags=["builtin", "travel", "sub-agent"],
                ),
            )
        )

    coordinator = AgentManifest(
        id="agent-builtin-travel-coordinator",
        name="CognitiveTravelCoordinator",
        description="Multi-agent cognitive travel planning coordinator",
        entrypoint="brain.travel.cognitive.CognitiveTravelCoordinator",
        runtime=RuntimeSpec(token_budget=5000, timeout_s=300),
        capabilities=CapabilitiesSpec(
            intents=["plan_trip", "book_travel", "travel_advice"],
            tags=["builtin", "travel", "coordinator"],
        ),
        subagents=SubagentsSpec(children=child_refs),
    )

    return [*sub_agent_manifests, coordinator]


def _build_meeting_agents() -> list[Any]:
    """Build manifests for the MeetingAgentOrchestrator + 4 sub-agents."""
    from brain.agent_builder.models import (
        AgentManifest,
        AgentRef,
        CapabilitiesSpec,
        RuntimeSpec,
        SubagentsSpec,
    )

    # (builtin_id_suffix, name, intents, role, when_to_call) — pipeline order
    _SUB_AGENT_DEFS = [
        (
            "extractor",
            "MeetingExtractorAgent",
            ["extract_decisions", "extract_actions"],
            "Extraction",
            "First: extract decisions, actions, and questions from transcript",
        ),
        (
            "verifier",
            "MeetingVerifierAgent",
            ["verify_extraction", "deduplicate_actions"],
            "Verification",
            "Second: verify extraction quality and deduplicate items",
        ),
        (
            "planner",
            "MeetingPlannerAgent",
            ["plan_followups", "normalize_actions"],
            "Follow-up planning",
            "Third: plan and normalize follow-up actions",
        ),
        (
            "notifier",
            "MeetingNotifierAgent",
            ["notify_owners", "group_actions"],
            "Owner notification",
            "Fourth: group actions by owner for notification",
        ),
    ]

    sub_agent_manifests: list[AgentManifest] = []
    child_refs: list[AgentRef] = []

    for slug, name, intents, role, when_to_call in _SUB_AGENT_DEFS:
        builtin_id = f"agent-builtin-meeting-{slug}"
        child_refs.append(AgentRef(agent_id=builtin_id, role=role, when_to_call=when_to_call))
        sub_agent_manifests.append(
            AgentManifest(
                id=builtin_id,
                name=name,
                description=f"Meeting sub-agent: {role}",
                entrypoint=f"brain.decisions.meeting_agents.{name}",
                runtime=RuntimeSpec(token_budget=1000, timeout_s=60),
                capabilities=CapabilitiesSpec(
                    intents=intents,
                    tags=["builtin", "meeting", "sub-agent"],
                ),
            )
        )

    orchestrator = AgentManifest(
        id="agent-builtin-meeting-orchestrator",
        name="MeetingAgentOrchestrator",
        description="Role-based multi-agent pipeline for meeting-to-decisions workflows",
        entrypoint="brain.decisions.meeting_agents.MeetingAgentOrchestrator",
        runtime=RuntimeSpec(token_budget=2000, timeout_s=120),
        capabilities=CapabilitiesSpec(
            intents=["analyze_meeting", "extract_meeting_actions"],
            tags=["builtin", "meeting", "orchestrator"],
        ),
        subagents=SubagentsSpec(children=child_refs),
    )

    return [*sub_agent_manifests, orchestrator]
