"""Shared ingestion service used by CLI, tools, and adapters."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from brain.utils.hidden_paths import is_hidden_path

from .chunker import chunk_document
from .classifier import classify_capture
from .cleaners import clean_capture_text
from .extractor import extract_structure
from .models import RawCapture, RoutingDecision, SourceType, UserIntent
from .parser import parse_file
from .routing import route_capture

if TYPE_CHECKING:
    from brain.state import EventLog, FileHashStore, VectorStore


@dataclass(frozen=True)
class IngestOptions:
    """Behavior toggles for ingestion runs."""

    supported_extensions: tuple[str, ...]
    recursive: bool = True
    skip_hidden: bool = True
    # Directory a person chose to ingest, by typing or configuring it. Its own
    # location never makes its contents hidden. Leave unset for paths supplied by
    # agents or network callers: only the configured vault is trusted for those.
    trusted_root: Path | None = None
    incremental: bool = True
    force: bool = False
    max_chunk_size: int = 1100
    overlap: int = 180
    continue_on_error: bool = False
    force_index: bool = False
    include_globs: tuple[str, ...] = ()
    on_progress: Callable[[int, int, str], None] | None = field(
        default=None, compare=False, hash=False
    )
    progress_interval: int = 10


@dataclass
class IngestFileResult:
    """Per-file ingest result row."""

    path: str
    status: str
    doc_type: str | None = None
    chunk_count: int = 0
    error: str | None = None


@dataclass
class IngestSummary:
    """Summary returned by an ingest run."""

    indexed_count: int = 0
    skipped_count: int = 0
    skipped_unchanged: int = 0
    skipped_hidden: int = 0
    replaced_copies: int = 0
    kept_edited_copies: int = 0
    error_count: int = 0
    total_chunks: int = 0
    routing_counts: dict[str, int] = field(default_factory=dict)
    files: list[IngestFileResult] = field(default_factory=list)


@dataclass
class BatchReport:
    """Aggregate report from :meth:`IngestService.ingest_batch`.

    Stitches together per-path :class:`IngestSummary` results so callers
    (CLI flags, scheduled jobs) can present one consolidated view across
    a multi-path run without re-walking the filesystem themselves.
    """

    summary: IngestSummary = field(default_factory=IngestSummary)
    per_path: dict[str, IngestSummary] = field(default_factory=dict)
    errors: list[dict[str, str]] = field(default_factory=list)


class IngestService:
    """Reusable ingest pipeline with configurable behavior."""

    def __init__(
        self,
        vector_store: VectorStore,
        file_hash_store: FileHashStore,
        event_log: EventLog,
    ):
        self.vector_store = vector_store
        self.file_hash_store = file_hash_store
        self.event_log = event_log

    def ingest_path(self, path: Path, options: IngestOptions) -> IngestSummary:
        target_path = Path(path)
        if not target_path.exists():
            raise FileNotFoundError(f"Path does not exist: {target_path}")

        summary = IngestSummary()
        files = self.collect_files(target_path, options)
        total = len(files)
        for idx, file_path in enumerate(files):
            file_path = file_path.resolve()
            if options.on_progress and idx % options.progress_interval == 0:
                options.on_progress(summary.indexed_count, total, str(file_path))
            if self.is_hidden(file_path, options):
                summary.skipped_count += 1
                summary.skipped_hidden += 1
                continue

            try:
                if options.incremental and not options.force:
                    needs_update, content_hash = self.file_hash_store.needs_update(file_path)
                    if not needs_update:
                        summary.skipped_count += 1
                        summary.skipped_unchanged += 1
                        continue
                else:
                    content_hash = self.file_hash_store.compute_hash(file_path)

                doc = parse_file(file_path)
                capture = RawCapture(
                    source_type=SourceType.FILE,
                    source_ref=str(file_path),
                    title_hint=file_path.stem,
                    raw_text=doc.content,
                    checksum=content_hash,
                    user_intent=UserIntent.UNKNOWN,
                    metadata=doc.metadata or {},
                )
                note_type = classify_capture(capture)
                cleaned = clean_capture_text(doc.content)
                structure = extract_structure(cleaned.text, note_type=note_type)
                routing = route_capture(
                    capture,
                    note_type=note_type,
                    cleaned=cleaned,
                    structure=structure,
                )
                summary.routing_counts[routing.decision.value] = (
                    summary.routing_counts.get(routing.decision.value, 0) + 1
                )
                if routing.decision == RoutingDecision.DROP:
                    summary.skipped_count += 1
                    self.file_hash_store.record_ingest(file_path, content_hash, 0)
                    summary.files.append(
                        IngestFileResult(
                            path=str(file_path),
                            status="dropped",
                            doc_type=doc.doc_type,
                            chunk_count=0,
                        )
                    )
                    continue
                chunks = chunk_document(
                    doc,
                    max_chunk_size=options.max_chunk_size,
                    overlap=options.overlap,
                )
                indexed_chunks = chunks
                if routing.decision == RoutingDecision.RAW_ONLY and not options.force_index:
                    indexed_chunks = []
                # ``add_chunks`` self-deduplicates by chunk_hash and
                # cleans orphans for any paths it sees, so the prior
                # unconditional path-wide wipe is gone. Two cases still
                # need an explicit ``delete_by_path``:
                #   * ``force_index=True`` — caller wants a clean re-embed.
                #   * The new chunk list for this file is empty — there
                #     are no paths in the batch to drive ``add_chunks``'s
                #     orphan sweep, so we wipe stale rows here.
                delete_by_path = getattr(self.vector_store, "delete_by_path", None)
                if options.force_index and callable(delete_by_path):
                    delete_by_path(str(file_path))
                elif not indexed_chunks and callable(delete_by_path):
                    delete_by_path(str(file_path))
                added = 0
                if indexed_chunks:
                    added = self.vector_store.add_chunks(indexed_chunks) or 0
                # ``added`` is the count actually re-embedded; for the
                # file-hash bookkeeping we record the total chunk count
                # so re-ingest gating still has the right picture.
                self.file_hash_store.record_ingest(file_path, content_hash, len(indexed_chunks))
                self.event_log.log_ingest(
                    path=str(file_path),
                    doc_type=doc.doc_type,
                    chunk_count=len(indexed_chunks),
                    metadata={
                        **(doc.metadata or {}),
                        "routing_decision": routing.decision.value,
                        "utility_score": routing.utility_score,
                        "trust_score": routing.trust_score,
                        "durability_score": routing.durability_score,
                        "embedded_chunks": int(added),
                    },
                )

                summary.indexed_count += 1
                summary.total_chunks += len(indexed_chunks)
                summary.files.append(
                    IngestFileResult(
                        path=str(file_path),
                        status="indexed",
                        doc_type=doc.doc_type,
                        chunk_count=len(indexed_chunks),
                    )
                )
            except Exception as exc:
                summary.error_count += 1
                summary.files.append(
                    IngestFileResult(
                        path=str(file_path),
                        status="error",
                        error=str(exc),
                    )
                )
                if not options.continue_on_error:
                    raise

        return summary

    def ingest_batch(
        self,
        paths: list[Path],
        options: IngestOptions,
    ) -> BatchReport:
        """Run :meth:`ingest_path` over many paths and aggregate the results.

        Useful when a caller wants one structured report across a batch
        — e.g., a scheduler ingesting a directory tree split by topic, or
        a future tool that wants to issue one progress callback per
        batch rather than per file.
        """
        report = BatchReport()
        for path in paths:
            target = Path(path)
            try:
                summary = self.ingest_path(target, options)
            except FileNotFoundError as exc:
                report.errors.append({"path": str(target), "error": str(exc)})
                continue
            except Exception as exc:
                report.errors.append({"path": str(target), "error": str(exc)})
                if not options.continue_on_error:
                    raise
                continue
            report.per_path[str(target)] = summary
            agg = report.summary
            agg.indexed_count += summary.indexed_count
            agg.skipped_count += summary.skipped_count
            agg.skipped_unchanged += summary.skipped_unchanged
            agg.skipped_hidden += summary.skipped_hidden
            agg.error_count += summary.error_count
            agg.total_chunks += summary.total_chunks
            for decision, count in summary.routing_counts.items():
                agg.routing_counts[decision] = agg.routing_counts.get(decision, 0) + count
            agg.files.extend(summary.files)
        return report

    @staticmethod
    def is_hidden(file_path: Path, options: IngestOptions) -> bool:
        """Whether *options* exclude *file_path* for being hidden."""
        if not options.skip_hidden or not is_hidden_path(file_path):
            return False
        root = options.trusted_root
        if root is None:
            from brain.config import get_settings

            root = get_settings().paths.vault
        return is_hidden_path(file_path.resolve(), Path(root).resolve())

    def collect_files(self, path: Path, options: IngestOptions) -> list[Path]:
        """Resolve the concrete file list for this ingest run."""
        return self._collect_files(Path(path), options)

    @staticmethod
    def _collect_files(path: Path, options: IngestOptions) -> list[Path]:
        if path.is_file():
            return [path]

        files: list[Path] = []
        for ext in options.supported_extensions:
            pattern = f"*{ext}"
            if options.recursive:
                files.extend(path.rglob(pattern))
            else:
                files.extend(path.glob(pattern))

        if options.include_globs:
            filtered: list[Path] = []
            for f in files:
                rel = str(f.relative_to(path))
                if any(fnmatch.fnmatch(rel, g) for g in options.include_globs):
                    filtered.append(f)
            files = filtered

        return sorted(files)
