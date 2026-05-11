"""Built-in advisory agent catalog for SecondBrain builder surfaces."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ._catalog_tools import ADVISORY_READ_ONLY_BLOCKED_TOOLS, READ_ONLY_TOOL_POLICIES
from .models import (
    AgentManifest,
    CapabilitiesSpec,
    EvalSpec,
    IOContract,
    MemorySpec,
    RuntimeSpec,
    ToolsSpec,
)

ADVISORY_READ_ONLY_TAG = "advisory-read-only"
CAPABILITY_CATALOG_TAG = "capability-catalog"
_MemoryNeed = Literal["short_term", "episodic", "long_term"]


@dataclass(frozen=True)
class AgentCapabilityProfile:
    """Capability metadata attached to catalog-backed agents."""

    domains: tuple[str, ...]
    patterns: tuple[str, ...]
    modalities: tuple[str, ...] = ("text",)
    safety_profile: str = "advisory_read_only"


@dataclass(frozen=True)
class BuiltinAgentDefinition:
    """Static definition used to build a registry-backed catalog agent."""

    ordinal: int
    slug: str
    name: str
    description: str
    intents: tuple[str, ...]
    profile: AgentCapabilityProfile
    tool_policies: tuple[str, ...]
    safety_notes: tuple[str, ...] = ()
    eval_smoke: tuple[str, ...] = ()
    memory_needs: tuple[_MemoryNeed, ...] = ()
    extra_tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def agent_id(self) -> str:
        return f"agent-builtin-catalog-{self.slug}"

    @property
    def prompt_id(self) -> str:
        return f"agents.catalog.{self.slug.replace('-', '_')}"

    @property
    def tool_allowlist(self) -> tuple[str, ...]:
        tools: list[str] = []
        for policy in self.tool_policies:
            tools.extend(READ_ONLY_TOOL_POLICIES[policy])
        return tuple(dict.fromkeys(tools))


def iter_builtin_agent_definitions() -> tuple[BuiltinAgentDefinition, ...]:
    """Return the deterministic built-in advisory catalog."""

    return _CATALOG


def get_builtin_agent_definition(id_or_slug: str) -> BuiltinAgentDefinition | None:
    """Resolve a catalog definition by agent id, slug, name, or prompt id."""

    needle = str(id_or_slug).strip()
    for definition in _CATALOG:
        if needle in {
            definition.agent_id,
            definition.slug,
            definition.name,
            definition.prompt_id,
        }:
            return definition
    return None


def build_builtin_agent_manifest(definition: BuiltinAgentDefinition) -> AgentManifest:
    """Build a template-runtime manifest for a catalog definition."""

    runtime = _runtime_for_definition(definition)
    tags = [
        "builtin",
        CAPABILITY_CATALOG_TAG,
        ADVISORY_READ_ONLY_TAG,
        definition.slug,
        *definition.extra_tags,
        *definition.profile.domains,
    ]
    return AgentManifest(
        id=definition.agent_id,
        name=definition.name,
        slug=definition.slug,
        version="0.1.0",
        description=definition.description,
        entrypoint="template_runtime",
        runtime=runtime,
        capabilities=CapabilitiesSpec(
            intents=list(definition.intents),
            tags=list(dict.fromkeys(tags)),
            domains=list(definition.profile.domains),
            patterns=list(definition.profile.patterns),
            modalities=list(definition.profile.modalities),
            safety_profile=definition.profile.safety_profile,
            io_contract=IOContract(
                inputs={
                    "task": "Question, decision, analysis request, or artifact to inspect.",
                    "context": "Optional local context, files, evidence, or constraints.",
                },
                outputs={
                    "answer": "Advisory read-only analysis, plan, draft, or explanation.",
                    "evidence": "Citations, retrieved context, assumptions, and uncertainty notes.",
                },
            ),
        ),
        tools=ToolsSpec(
            tool_allowlist=list(definition.tool_allowlist),
            tool_policies={
                "aliases": list(definition.tool_policies),
                "advisory_read_only": True,
                "blocked_tools": sorted(ADVISORY_READ_ONLY_BLOCKED_TOOLS),
                "safety_notes": list(definition.safety_notes),
            },
        ),
        memory=MemorySpec(
            needs=list(definition.memory_needs),
            namespace=definition.slug if definition.memory_needs else "",
        ),
        eval=EvalSpec(
            golden_tests=[
                f"{definition.name} responds to its primary advisory intent without side effects.",
                *definition.eval_smoke,
            ],
            smoke=[
                f"agent supports {definition.intents[0]}",
                "agent returns advisory read-only output",
            ],
        ),
    )


def _runtime_for_definition(definition: BuiltinAgentDefinition) -> RuntimeSpec:
    if definition.slug == "domain-transforming-integration":
        return RuntimeSpec(max_turns=8, token_budget=4000, timeout_s=300)
    if set(definition.tool_policies) & {"research", "data", "document", "code", "perception"}:
        return RuntimeSpec(max_turns=8, token_budget=3000, timeout_s=240)
    return RuntimeSpec(max_turns=8, token_budget=2000, timeout_s=180)


def _definition(
    ordinal: int,
    slug: str,
    name: str,
    description: str,
    *,
    intents: tuple[str, ...],
    domains: tuple[str, ...],
    patterns: tuple[str, ...],
    tool_policies: tuple[str, ...],
    modalities: tuple[str, ...] = ("text",),
    safety_notes: tuple[str, ...] = (),
    eval_smoke: tuple[str, ...] = (),
    memory_needs: tuple[_MemoryNeed, ...] = (),
    extra_tags: tuple[str, ...] = (),
) -> BuiltinAgentDefinition:
    return BuiltinAgentDefinition(
        ordinal=ordinal,
        slug=slug,
        name=name,
        description=description,
        intents=intents,
        profile=AgentCapabilityProfile(
            domains=domains,
            patterns=patterns,
            modalities=modalities,
        ),
        tool_policies=tool_policies,
        safety_notes=safety_notes,
        eval_smoke=eval_smoke,
        memory_needs=memory_needs,
        extra_tags=extra_tags,
    )


_HIGH_IMPACT_NOTE = (
    "Stay advisory and informational; require a qualified professional for regulated decisions."
)
_NO_CONTROL_NOTE = (
    "Do not control devices, actuators, accounts, markets, messages, or external systems."
)

_CATALOG: tuple[BuiltinAgentDefinition, ...] = (
    _definition(
        1,
        "autonomous-decision-making",
        "AutonomousDecisionMakingAgent",
        "Structures options, tradeoffs, evidence, and decision recommendations.",
        intents=("autonomous_decision_analysis", "decision_tradeoff_review"),
        domains=("decision-support",),
        patterns=("plan-execute", "reflexion"),
        tool_policies=("core",),
    ),
    _definition(
        2,
        "planning",
        "PlanningAgent",
        "Decomposes goals into sequenced plans, risks, owners, and checkpoints.",
        intents=("planning_decompose_goal", "planning_sequence_work"),
        domains=("planning",),
        patterns=("plan-execute",),
        tool_policies=("core",),
    ),
    _definition(
        3,
        "memory-augmented",
        "MemoryAugmentedAgent",
        "Uses persistent memory recall to personalize and contextualize answers.",
        intents=("memory_augmented_answer", "memory_context_review"),
        domains=("memory", "personalization"),
        patterns=("react", "memory"),
        tool_policies=("core",),
        memory_needs=("short_term", "long_term"),
    ),
    _definition(
        4,
        "knowledge-retrieval",
        "KnowledgeRetrievalAgent",
        "Retrieves, compares, and cites local and optional web knowledge sources.",
        intents=("knowledge_retrieval_answer", "knowledge_source_compare"),
        domains=("retrieval", "knowledge"),
        patterns=("rag",),
        tool_policies=("research",),
    ),
    _definition(
        5,
        "document-intelligence",
        "DocumentIntelligenceAgent",
        "Extracts, summarizes, and verifies information from local documents.",
        intents=("document_intelligence_extract", "document_evidence_review"),
        domains=("documents",),
        patterns=("rag", "reflexion"),
        tool_policies=("document",),
    ),
    _definition(
        6,
        "scientific-research",
        "ScientificResearchAgent",
        "Synthesizes research questions, evidence, methods, and limitations.",
        intents=("scientific_research_synthesis", "scientific_literature_review"),
        domains=("science", "research"),
        patterns=("rag", "reflexion"),
        tool_policies=("research",),
    ),
    _definition(
        7,
        "tool-using",
        "ToolUsingAgent",
        "Selects and applies read-only tools with explicit observations.",
        intents=("tool_using_readonly_task", "tool_selection_explain"),
        domains=("tools",),
        patterns=("react",),
        tool_policies=("core",),
    ),
    _definition(
        8,
        "agentic-workflow",
        "AgenticWorkflowAgent",
        "Designs and inspects agentic workflows without creating or executing them.",
        intents=("agentic_workflow_design", "workflow_readonly_review"),
        domains=("workflow", "agents"),
        patterns=("plan-execute", "multi-agent"),
        tool_policies=("workflow",),
    ),
    _definition(
        9,
        "data-analysis",
        "DataAnalysisAgent",
        "Inspects local datasets, runs read-only queries, and explains findings.",
        intents=("data_analysis_readonly", "dataset_pattern_explain"),
        domains=("analytics", "data"),
        patterns=("react", "rag"),
        tool_policies=("data",),
    ),
    _definition(
        10,
        "verification-validation",
        "VerificationValidationAgent",
        "Checks claims, outputs, and plans against evidence and eval signals.",
        intents=("verification_validation_review", "claim_quality_check"),
        domains=("quality", "verification"),
        patterns=("reflexion",),
        tool_policies=("eval",),
    ),
    _definition(
        11,
        "general-problem-solver",
        "GeneralProblemSolverAgent",
        "Routes ambiguous problems into a clear solution approach.",
        intents=("general_problem_solve", "problem_route_and_plan"),
        domains=("general", "reasoning"),
        patterns=("router", "plan-execute"),
        tool_policies=("core",),
    ),
    _definition(
        12,
        "code-generation",
        "CodeGenerationAgent",
        "Drafts code and patch text from repository evidence without editing files.",
        intents=("code_generation_advisory", "code_patch_draft"),
        domains=("software", "code"),
        patterns=("plan-execute", "react"),
        tool_policies=("code",),
        safety_notes=("Return code or patch text only; do not write files or commit changes.",),
    ),
    _definition(
        13,
        "security-hardened",
        "SecurityHardenedAgent",
        "Reviews designs and code for security risks with conservative guidance.",
        intents=("security_hardened_review", "security_risk_assessment"),
        domains=("security", "software"),
        patterns=("hitl", "reflexion"),
        tool_policies=("code",),
        safety_notes=(
            "Do not exploit systems, exfiltrate secrets, bypass controls, or provide offensive instructions.",  # noqa: E501
        ),
    ),
    _definition(
        14,
        "self-improving",
        "SelfImprovingAgent",
        "Analyzes eval feedback and proposes bounded improvement ideas.",
        intents=("self_improving_review", "improvement_candidate_rank"),
        domains=("quality", "improvement"),
        patterns=("reflexion",),
        tool_policies=("eval",),
    ),
    _definition(
        15,
        "conversational",
        "ConversationalAgent",
        "Maintains a helpful, context-aware conversation over local evidence.",
        intents=("conversational_assist", "conversation_context_answer"),
        domains=("conversation",),
        patterns=("conversation", "react"),
        tool_policies=("core",),
        memory_needs=("short_term",),
    ),
    _definition(
        16,
        "content-creation",
        "ContentCreationAgent",
        "Drafts and critiques content using local documents and constraints.",
        intents=("content_creation_draft", "content_revision_review"),
        domains=("content", "documents"),
        patterns=("plan-execute", "reflexion"),
        tool_policies=("document",),
    ),
    _definition(
        17,
        "recommendation",
        "RecommendationAgent",
        "Ranks options with evidence, preferences, uncertainty, and caveats.",
        intents=("recommendation_rank_options", "preference_based_recommend"),
        domains=("recommendation",),
        patterns=("rag", "reflexion"),
        tool_policies=("research",),
    ),
    _definition(
        18,
        "vision-language",
        "VisionLanguageAgent",
        "Answers questions over images and local context.",
        intents=("vision_language_analyze", "image_context_reason"),
        domains=("vision", "multimodal"),
        patterns=("react", "rag"),
        modalities=("text", "image"),
        tool_policies=("perception",),
    ),
    _definition(
        19,
        "audio-processing",
        "AudioProcessingAgent",
        "Transcribes and analyzes local voice notes with context-aware summaries.",
        intents=("audio_processing_transcribe", "audio_context_summarize"),
        domains=("audio", "multimodal"),
        patterns=("react", "rag"),
        modalities=("text", "audio"),
        tool_policies=("perception",),
    ),
    _definition(
        20,
        "physical-world-sensing",
        "PhysicalWorldSensingAgent",
        "Reviews local perception signals and recent source context.",
        intents=("physical_world_signal_review", "sensor_context_summarize"),
        domains=("perception", "indriya"),
        patterns=("react", "rag"),
        modalities=("text", "image", "audio", "sensor"),
        tool_policies=("perception",),
        safety_notes=(_NO_CONTROL_NOTE,),
    ),
    _definition(
        21,
        "ethical-reasoning",
        "EthicalReasoningAgent",
        "Surfaces stakeholders, harms, duties, uncertainty, and safer alternatives.",
        intents=("ethical_reasoning_review", "stakeholder_harm_analysis"),
        domains=("ethics", "governance"),
        patterns=("reflexion",),
        tool_policies=("core",),
        safety_notes=("Do not launder policy violations as ethical recommendations.",),
    ),
    _definition(
        22,
        "explainable",
        "ExplainableAgent",
        "Explains answers, assumptions, evidence paths, and uncertainty.",
        intents=("explainable_answer", "reasoning_trace_explain"),
        domains=("explainability",),
        patterns=("reflexion",),
        tool_policies=("core",),
    ),
    _definition(
        23,
        "healthcare-intelligence",
        "HealthcareIntelligenceAgent",
        "Summarizes health-related information for research and preparation only.",
        intents=("healthcare_intelligence_summary", "medical_literature_context"),
        domains=("healthcare", "research"),
        patterns=("rag", "reflexion"),
        tool_policies=("research",),
        safety_notes=(
            _HIGH_IMPACT_NOTE,
            "Do not diagnose, prescribe, triage emergencies, or replace clinician judgment.",
        ),
    ),
    _definition(
        24,
        "scientific-discovery",
        "ScientificDiscoveryAgent",
        "Generates hypotheses, experiment ideas, and evidence-gap maps.",
        intents=("scientific_discovery_hypothesize", "experiment_idea_map"),
        domains=("science", "discovery"),
        patterns=("plan-execute", "rag"),
        tool_policies=("research",),
    ),
    _definition(
        25,
        "financial-advisory",
        "FinancialAdvisoryAgent",
        "Analyzes financial context and scenarios without personalized advice or trades.",
        intents=("financial_advisory_analysis", "financial_scenario_compare"),
        domains=("finance", "analytics"),
        patterns=("rag", "reflexion"),
        tool_policies=("data", "research"),
        safety_notes=(
            _HIGH_IMPACT_NOTE,
            "Do not give personalized investment advice, execute trades, or guarantee outcomes.",
        ),
    ),
    _definition(
        26,
        "legal-intelligence",
        "LegalIntelligenceAgent",
        "Summarizes legal documents and issues for informational preparation only.",
        intents=("legal_intelligence_summary", "legal_document_context_review"),
        domains=("legal", "documents"),
        patterns=("rag", "reflexion"),
        tool_policies=("document", "research"),
        safety_notes=(
            _HIGH_IMPACT_NOTE,
            "Do not provide legal determinations or replace licensed counsel.",
        ),
    ),
    _definition(
        27,
        "education-intelligence",
        "EducationIntelligenceAgent",
        "Builds learning plans, explanations, quizzes, and feedback from evidence.",
        intents=("education_intelligence_tutor", "learning_plan_build"),
        domains=("education",),
        patterns=("plan-execute", "rag"),
        tool_policies=("research",),
    ),
    _definition(
        28,
        "collective-intelligence",
        "CollectiveIntelligenceAgent",
        "Synthesizes multiple viewpoints and identifies consensus, dissent, and gaps.",
        intents=("collective_intelligence_synthesize", "multi_perspective_review"),
        domains=("collective-intelligence", "collaboration"),
        patterns=("multi-agent",),
        tool_policies=("core",),
    ),
    _definition(
        29,
        "embodied-intelligence",
        "EmbodiedIntelligenceAgent",
        "Reasons about embodied tasks from provided perception data without control.",
        intents=("embodied_intelligence_reason", "embodied_task_plan_review"),
        domains=("embodied", "perception"),
        patterns=("plan-execute", "perception"),
        modalities=("text", "image", "audio", "sensor"),
        tool_policies=("perception",),
        safety_notes=(_NO_CONTROL_NOTE,),
    ),
    _definition(
        30,
        "domain-transforming-integration",
        "DomainTransformingIntegrationAgent",
        "Maps domain workflows into integration concepts, data flows, and constraints.",
        intents=("domain_transforming_integration_design", "cross_domain_system_map"),
        domains=("integration", "systems", "data"),
        patterns=("plan-execute", "router"),
        tool_policies=("data", "research"),
    ),
)
