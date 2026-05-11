"""Ingest module for parsing, chunking, normalization, capture, and replay."""

from .artifact_store import ArtifactStore
from .capture_store import CaptureStore
from .chunker import Chunk, chunk_document
from .git_ingest import GitIngestOptions, clone_and_ingest

# Input OS models and pipeline
from .models import (
    CaptureStatus,
    DistilledArtifact,
    DistilledArtifactType,
    NormalizedNote,
    NoteType,
    OpenLoopItem,
    OpenLoopStatus,
    PromotionState,
    RawCapture,
    RoutingDecision,
    SourceType,
    UserIntent,
)
from .normalization import normalize_event
from .parser import (
    ParsedDocument,
    parse_csv,
    parse_docx,
    parse_epub,
    parse_file,
    parse_html,
    parse_markdown,
    parse_pdf,
    parse_pptx,
    parse_text,
    parse_xlsx,
)
from .pipeline import PipelineResult, persist_capture, process_capture
from .refinery_store import RefineryStore
from .reindex_integrity import DriftRecord, ReindexIntegrityService, RepairResult, VerifyResult
from .replay import ReplayService
from .service import IngestFileResult, IngestOptions, IngestService, IngestSummary
from .source_store import IngestSource, IngestSourceStore
from .types import (
    ClassificationLabel,
    NormalizedSegment,
    PromotionRecord,
    SegmentScore,
    SegmentType,
)
from .types import (
    RawArtifact as RefineryRawArtifact,
)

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
