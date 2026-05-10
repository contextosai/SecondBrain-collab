"""Data Agent — unified interface over context retrieval, SQL, and workflows."""

from brain.data_agent.agent import DataAgent, DataAgentResult
from brain.data_agent.catalog import (
    DatasetSpec,
    EntitySpec,
    JoinSpec,
    MetricSpec,
    PolicySpec,
    SemanticCatalog,
    build_semantic_catalog,
)
from brain.data_agent.intent import (
    ClassifiedIntent,
    QueryIntent,
    classify_query,
    classify_query_hybrid,
    classify_query_llm,
)
from brain.data_agent.semantic import (
    SemanticAnalysisPlan,
    VerificationCheck,
    build_semantic_plan,
)

__all__ = [
    "DataAgent",
    "DataAgentResult",
    "DatasetSpec",
    "EntitySpec",
    "JoinSpec",
    "MetricSpec",
    "PolicySpec",
    "SemanticCatalog",
    "ClassifiedIntent",
    "QueryIntent",
    "SemanticAnalysisPlan",
    "VerificationCheck",
    "classify_query",
    "classify_query_llm",
    "classify_query_hybrid",
    "build_semantic_plan",
    "build_semantic_catalog",
]
