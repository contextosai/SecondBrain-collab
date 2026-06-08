"""Memory subsystem exports."""

from __future__ import annotations

from typing import Any

from brain.memory.consolidator import (
    DecayReport,
    MemoryConsolidator,
    SynthesisCandidate,
    SynthesisReport,
)
from brain.memory.embeddings import MemoryEmbeddingBackend, cosine_similarity
from brain.memory.evals import MemoryGovernanceEvalReport, evaluate_memory_governance
from brain.memory.extractor import ExtractionResult, MemoryExtractor
from brain.memory.governance import (
    build_memory_use_rationale,
    detect_memory_contradictions,
    effective_memory_confidence,
    memory_confidence,
    memory_provenance,
)
from brain.memory.models import (
    MEMORY_RELATION_DERIVES,
    MEMORY_RELATION_EXTENDS,
    MEMORY_RELATION_TYPES,
    MEMORY_RELATION_UPDATES,
    Episode,
    EpisodicEvent,
    LongTermMemory,
    MemoryContext,
    MemoryLink,
    MemorySearchResult,
    RecallManifest,
    RecallManifestEntry,
    RecallMetrics,
    SourceEvidenceSearchResult,
    SourceEvidenceUnit,
    WorkingMemoryItem,
)
from brain.memory.policy import MemoryPolicy
from brain.memory.procedural import (
    PROCEDURAL_CATEGORY,
    ProceduralMemoryExtractor,
    ProceduralMemoryResult,
)
from brain.memory.retriever import (
    MemoryRetrievalMode,
    MemoryRetriever,
    MemorySemanticIndex,
    SourceEvidenceRetriever,
    SourceEvidenceSemanticIndex,
)
from brain.memory.store import MemoryStore, content_hash

__all__ = [
    "Episode",
    "EpisodicEvent",
    "LongTermMemory",
    "MemoryContext",
    "MemoryLink",
    "MemorySearchResult",
    "RecallManifest",
    "RecallManifestEntry",
    "RecallMetrics",
    "SourceEvidenceSearchResult",
    "SourceEvidenceUnit",
    "WorkingMemoryItem",
    "MemoryStore",
    "content_hash",
    "MemoryEmbeddingBackend",
    "cosine_similarity",
    "MemoryRetriever",
    "MemoryRetrievalMode",
    "MemorySemanticIndex",
    "SourceEvidenceRetriever",
    "SourceEvidenceSemanticIndex",
    "MemoryExtractor",
    "ExtractionResult",
    "MemoryConsolidator",
    "SynthesisCandidate",
    "SynthesisReport",
    "DecayReport",
    "MemoryPolicy",
    "PROCEDURAL_CATEGORY",
    "ProceduralMemoryExtractor",
    "ProceduralMemoryResult",
    "MemoryGovernanceEvalReport",
    "evaluate_memory_governance",
    "build_memory_use_rationale",
    "detect_memory_contradictions",
    "effective_memory_confidence",
    "memory_confidence",
    "memory_provenance",
    "MEMORY_RELATION_DERIVES",
    "MEMORY_RELATION_UPDATES",
    "MEMORY_RELATION_EXTENDS",
    "MEMORY_RELATION_TYPES",
    "MemoryReviewProposal",
    "MemoryReviewQueueStore",
]


def __getattr__(name: str) -> Any:
    if name in {"MemoryReviewProposal", "MemoryReviewQueueStore"}:
        from brain.memory.review_queue import MemoryReviewProposal, MemoryReviewQueueStore

        return {
            "MemoryReviewProposal": MemoryReviewProposal,
            "MemoryReviewQueueStore": MemoryReviewQueueStore,
        }[name]
    raise AttributeError(name)
