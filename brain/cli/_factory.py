"""Shared factory helpers and singleton accessors for CLI commands."""

import logging
from typing import TYPE_CHECKING

from rich.console import Console

from brain.config import get_settings as _get_settings
from brain.kernel.tooling.registry import register_bootstrap_hook
from brain.providers import make_provider
from brain.runtime.service_factory import (
    ensure_runtime_initialized as _ensure_initialized,
)
from brain.runtime.service_factory import (
    get_event_log,
    get_file_hash_store,
    get_memory_store,
    get_retriever,
    get_vector_store,
)
from brain.runtime.service_factory import (
    get_memory_retriever as _get_memory_retriever,
)

if TYPE_CHECKING:
    from brain.ontology.service import OntologyService
from brain.a2a import A2ABus, AgentCardRegistry
from brain.adapters.mcp import MCPHost
from brain.decisions import DecisionCatalog, DecisionPolicyCatalog, RuntimeDecisionStore
from brain.graph import ContextGraphStore, PeopleGraphService
from brain.identity import EntityRegistry, LineageStore
from brain.intelligence import (
    AutonomousResearchLearner,
    ChiefOfStaff,
    Dreamer,
    FeedbackStore,
    IgnoranceDetector,
    InsightStore,
    MemoryReorganizer,
    MetaCognition,
    ReorganizeProposalStore,
    ResearchQueueStore,
)
from brain.mcp import MCPService, build_mcp_host
from brain.memory import (
    MemoryConsolidator,
    MemoryExtractor,
    MemoryPolicy,
)
from brain.obs import DecisionTraceStore
from brain.ontology import GlossaryRegistry, OntologyRegistry, SchemaRegistry
from brain.orchestrator import ApprovalStore
from brain.retrieve import HybridRetriever
from brain.security import ConsentStore
from brain.state import EventLog, RegistrySnapshotStore

console = Console()
logger = logging.getLogger(__name__)


def _register_kernel_bootstrap_hooks() -> None:
    """Register higher-layer tool hooks with the kernel default registry."""
    try:
        from brain.agent.spawn_tool import register_spawn_tool

        register_bootstrap_hook(register_spawn_tool)
    except Exception as exc:
        logger.debug("Skipping kernel bootstrap hook registration: %s", exc)


_register_kernel_bootstrap_hooks()


def get_settings():
    return _get_settings()


def get_ingest_source_store():
    """Get the ingest source store instance."""
    from brain.ingest import IngestSourceStore

    settings = _ensure_initialized()
    return IngestSourceStore(settings.paths.db_path)


def get_graph_store() -> ContextGraphStore:
    settings = _ensure_initialized()
    return ContextGraphStore(settings.paths.db_path)


def get_people_graph_service() -> PeopleGraphService:
    settings = _ensure_initialized()
    return PeopleGraphService(settings.paths.db_path)


def get_decision_catalog() -> DecisionCatalog:
    settings = _ensure_initialized()
    return DecisionCatalog(settings.paths.db_path)


def get_decision_policy_catalog() -> DecisionPolicyCatalog:
    settings = _ensure_initialized()
    return DecisionPolicyCatalog(settings.paths.db_path)


def get_entity_registry() -> EntityRegistry:
    settings = _ensure_initialized()
    return EntityRegistry(settings.paths.db_path)


def get_lineage_store() -> LineageStore:
    settings = _ensure_initialized()
    return LineageStore(settings.paths.db_path)


def get_ontology_registry() -> OntologyRegistry:
    settings = _ensure_initialized()
    return OntologyRegistry(settings.paths.db_path)


def get_glossary_registry() -> GlossaryRegistry:
    settings = _ensure_initialized()
    return GlossaryRegistry(settings.paths.db_path)


def get_schema_registry() -> SchemaRegistry:
    settings = _ensure_initialized()
    return SchemaRegistry(settings.paths.db_path)


def get_ontology_service(*, auto_seed: bool = False) -> "OntologyService":
    from brain.ontology.service import OntologyService

    settings = _ensure_initialized()
    return OntologyService(settings.paths.db_path, auto_seed=auto_seed)


def get_consent_store() -> ConsentStore:
    settings = _ensure_initialized()
    return ConsentStore(settings.paths.db_path)


def get_approval_store() -> ApprovalStore:
    settings = _ensure_initialized()
    return ApprovalStore(settings.paths.db_path)


def get_mcp_host() -> MCPHost:
    settings = _ensure_initialized()
    return build_mcp_host(settings)


def get_mcp_service() -> MCPService:
    settings = _ensure_initialized()
    return MCPService(
        settings,
        event_log=get_event_log(),
        vector_store=get_vector_store(),
        file_hash_store=get_file_hash_store(),
    )


def get_apple_service(*, preferred_provider: str | None = None):
    from brain.apple import AppleIntegrationService

    settings = _ensure_initialized()
    service_settings = settings
    if preferred_provider in {"auto", "native", "mcp"}:
        service_settings = settings.model_copy(deep=True)
        service_settings.apple.preferred_provider = preferred_provider
        if preferred_provider == "native":
            service_settings.apple.mcp_server_name = None
    return AppleIntegrationService(
        settings=service_settings,
        event_log=get_event_log(),
    )


def get_a2a_bus() -> A2ABus:
    settings = _ensure_initialized()
    return A2ABus(db_path=settings.paths.db_path, event_log=get_event_log())


def get_agent_card_registry() -> AgentCardRegistry:
    settings = _ensure_initialized()
    return AgentCardRegistry(db_path=settings.paths.db_path)


def get_runtime_decision_store() -> RuntimeDecisionStore:
    settings = _ensure_initialized()
    return RuntimeDecisionStore(settings.paths.db_path)


def get_trace_store() -> DecisionTraceStore:
    settings = _ensure_initialized()
    return DecisionTraceStore(settings.paths.db_path)


def get_registry_snapshot_store() -> RegistrySnapshotStore:
    settings = _ensure_initialized()
    return RegistrySnapshotStore(settings.paths.db_path)


def get_memory_extractor() -> MemoryExtractor | None:
    settings = _ensure_initialized()
    store = get_memory_store()
    if store is None:
        return None
    return MemoryExtractor(
        store,
        llm_extraction=settings.memory.llm_extraction,
    )


def get_memory_retriever():
    return _get_memory_retriever()


def get_memory_consolidator() -> MemoryConsolidator | None:
    settings = _ensure_initialized()
    store = get_memory_store()
    if store is None:
        return None
    embedding_backend = getattr(store.semantic_index, "embedding_backend", None)
    return MemoryConsolidator(
        store,
        policy=MemoryPolicy(settings.memory),
        dedup_sim_threshold=settings.memory.dedup.sim_threshold,
        ltm_budget=settings.memory.ltm_budget,
        embedding_backend=embedding_backend,
    )


def get_insight_store() -> InsightStore | None:
    settings = _ensure_initialized()
    if not settings.memory.enabled or not settings.intelligence.enabled:
        return None
    return InsightStore(settings.paths.db_path, event_log=get_event_log())


def get_feedback_store() -> FeedbackStore | None:
    settings = _ensure_initialized()
    if not settings.memory.enabled or not settings.intelligence.enabled:
        return None
    return FeedbackStore(settings.paths.db_path, event_log=get_event_log())


def get_dreamer() -> Dreamer | None:
    settings = _ensure_initialized()
    store = get_memory_store()
    if store is None:
        return None
    insight_store = get_insight_store()
    if insight_store is None:
        return None
    return Dreamer(
        memory_store=store,
        insight_store=insight_store,
        event_log=get_event_log(),
        dedup_threshold=settings.intelligence.dedup_threshold,
        auto_promote_threshold=settings.intelligence.auto_promote_threshold,
    )


def get_reorganize_store() -> ReorganizeProposalStore | None:
    settings = _ensure_initialized()
    if not settings.memory.enabled or not settings.intelligence.enabled:
        return None
    return ReorganizeProposalStore(settings.paths.db_path, event_log=get_event_log())


def get_reorganizer() -> MemoryReorganizer | None:
    store = get_memory_store()
    if store is None:
        return None
    proposal_store = get_reorganize_store()
    if proposal_store is None:
        return None
    return MemoryReorganizer(
        memory_store=store,
        proposal_store=proposal_store,
        event_log=get_event_log(),
    )


def get_travel_goal_manager():  # type: ignore[return]
    """Get a TravelGoalManager instance."""
    from brain.travel.goal_manager import TravelGoalManager

    settings = _ensure_initialized()
    return TravelGoalManager(settings.paths.db_path, event_log=get_event_log())


def get_travel_planner():  # type: ignore[return]
    """Get a TravelPlanner instance."""
    from brain.travel.planner import TravelPlanner

    settings = _ensure_initialized()
    return TravelPlanner(settings.paths.db_path, event_log=get_event_log())


def get_travel_simulator():  # type: ignore[return]
    """Get a TravelSimulator instance."""
    from brain.travel.simulator import TravelSimulator

    settings = _ensure_initialized()
    return TravelSimulator(settings.paths.db_path, event_log=get_event_log())


def get_trip_monitor():  # type: ignore[return]
    """Get a TripMonitor instance."""
    from brain.travel.monitor import TripMonitor

    settings = _ensure_initialized()
    return TripMonitor(settings.paths.db_path, event_log=get_event_log())


def get_meta_cognition() -> MetaCognition | None:
    feedback_store = get_feedback_store()
    if feedback_store is None:
        return None
    return MetaCognition(feedback_store=feedback_store, event_log=get_event_log())


def get_research_queue_store() -> ResearchQueueStore | None:
    settings = _ensure_initialized()
    if not settings.intelligence.enabled or not settings.intelligence.autonomous_research_enabled:
        return None
    return ResearchQueueStore(settings.paths.db_path, event_log=get_event_log())


def get_autonomous_research_learner(
    *,
    retriever: HybridRetriever | None = None,
    event_log: EventLog | None = None,
) -> AutonomousResearchLearner | None:
    settings = _ensure_initialized()
    queue_store = get_research_queue_store()
    if queue_store is None:
        return None
    resolved_retriever = retriever or get_retriever()
    resolved_event_log = event_log or get_event_log()
    return AutonomousResearchLearner(
        queue_store=queue_store,
        retriever=resolved_retriever,
        event_log=resolved_event_log,
        vault_path=settings.paths.vault,
        patch_dir=settings.intelligence.research_patch_dir,
        detector=IgnoranceDetector(),
        enabled=settings.intelligence.autonomous_research_enabled,
        auto_queue=settings.intelligence.ignorance_auto_queue,
        max_pending=settings.intelligence.research_queue_max_pending,
    )


def get_capture_store():
    """Get the capture store instance."""
    from brain.ingest.capture_store import CaptureStore

    settings = _ensure_initialized()
    return CaptureStore(settings.paths.db_path)


def get_artifact_store():
    """Get the distilled artifact store instance."""
    from brain.ingest.artifact_store import ArtifactStore

    settings = _ensure_initialized()
    return ArtifactStore(settings.paths.db_path)


def get_refinery_store():
    """Get the segment-level context refinery store."""
    from brain.ingest.refinery_store import RefineryStore

    settings = _ensure_initialized()
    return RefineryStore(settings.paths.db_path)


def get_context_refinery_service():
    """Get the context refinery orchestration service."""
    from brain.ingest.refinery import ContextRefineryService

    settings = _ensure_initialized()
    llm_provider = None
    if settings.scoring.llm_rerank_enabled and settings.scoring.llm_rerank_provider:
        try:
            llm_provider = make_provider(
                settings.scoring.llm_rerank_provider,
                settings.scoring.llm_rerank_model,
            )
        except Exception as exc:
            logger.warning("Context refinery LLM rerank disabled: %s", exc)
    return ContextRefineryService(
        settings.paths.db_path,
        ingest_settings=settings.ingest,
        scoring_settings=settings.scoring,
        promotion_settings=settings.promotion,
        llm_provider=llm_provider,
    )


def get_indriya_service():
    """Get the operational Indriya source runtime."""
    from brain.antahkarana.indriya import IndriyaService

    settings = _ensure_initialized()
    return IndriyaService(
        settings=settings,
        event_log=get_event_log(),
        vector_store=get_vector_store(),
        capture_store=get_capture_store(),
        apple_service=get_apple_service(),
    )


def get_antahkarana_decision_bridge():
    """Get an AntahkaranaDecisionBridge, or None if disabled."""
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.antahkarana.decision_bridge import AntahkaranaDecisionBridge

    settings = _ensure_initialized()
    ak_config = (
        AntahkaranaConfig(**settings.antahkarana.model_dump())
        if hasattr(settings, "antahkarana") and settings.antahkarana
        else AntahkaranaConfig()
    )
    if not ak_config.decision_bridge_enabled:
        return None
    store = get_runtime_decision_store()
    return AntahkaranaDecisionBridge(store=store, config=ak_config)


def get_chief_of_staff() -> ChiefOfStaff | None:
    settings = _ensure_initialized()
    if not settings.intelligence.enabled or not settings.intelligence.chief_of_staff_enabled:
        return None
    queue_store = get_research_queue_store()
    if queue_store is None:
        return None
    return ChiefOfStaff(
        db_path=settings.paths.db_path,
        vault_path=settings.paths.vault,
        research_queue_store=queue_store,
        event_log=get_event_log(),
    )
