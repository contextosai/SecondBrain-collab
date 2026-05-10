"""Ingest module for parsing, chunking, normalization, capture, and replay."""

from .parser import (
    parse_file,
    parse_markdown,
    parse_pdf,
    parse_text,
    parse_pptx,
    parse_docx,
    parse_html,
    parse_epub,
    parse_csv,
    parse_xlsx,
    ParsedDocument,
)
from .chunker import chunk_document, Chunk
from .normalization import normalize_event
from .replay import ReplayService
from .service import IngestFileResult, IngestOptions, IngestService, IngestSummary
from .reindex_integrity import DriftRecord, RepairResult, ReindexIntegrityService, VerifyResult
from .source_store import IngestSource, IngestSourceStore
from .git_ingest import clone_and_ingest, GitIngestOptions

# Input OS models and pipeline
from .models import (
    CaptureStatus,
    DistilledArtifact,
    DistilledArtifactType,
    NoteType,
    NormalizedNote,
    OpenLoopItem,
    OpenLoopStatus,
    PromotionState,
    RawCapture,
    RoutingDecision,
    SourceType,
    UserIntent,
)
from .capture_store import CaptureStore
from .artifact_store import ArtifactStore
from .refinery_store import RefineryStore
from .types import (
    ClassificationLabel,
    NormalizedSegment,
    PromotionRecord,
    RawArtifact as RefineryRawArtifact,
    SegmentScore,
    SegmentType,
)
from .pipeline import PipelineResult, persist_capture, process_capture

__all__ = [
    "parse_file",
    "parse_markdown",
    "parse_pdf",
    "parse_text",
    "parse_pptx",
    "parse_docx",
    "parse_html",
    "parse_epub",
    "parse_csv",
    "parse_xlsx",
    "ParsedDocument",
    "chunk_document",
    "Chunk",
    "normalize_event",
    "ReplayService",
    "IngestService",
    "IngestOptions",
    "IngestSummary",
    "IngestFileResult",
    "DriftRecord",
    "VerifyResult",
    "RepairResult",
    "ReindexIntegrityService",
    "clone_and_ingest",
    "GitIngestOptions",
    "IngestSource",
    "IngestSourceStore",
    # Input OS
    "CaptureStatus",
    "CaptureStore",
    "ArtifactStore",
    "DistilledArtifact",
    "DistilledArtifactType",
    "ClassificationLabel",
    "NoteType",
    "NormalizedNote",
    "NormalizedSegment",
    "OpenLoopItem",
    "OpenLoopStatus",
    "PipelineResult",
    "PromotionState",
    "PromotionRecord",
    "persist_capture",
    "RawCapture",
    "RefineryRawArtifact",
    "RefineryStore",
    "RoutingDecision",
    "SegmentScore",
    "SegmentType",
    "SourceType",
    "UserIntent",
    "process_capture",
]
