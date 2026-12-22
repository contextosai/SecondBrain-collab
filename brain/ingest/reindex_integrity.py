"""Integrity helpers for vector/hash reindex verification and repair."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from brain.ingest.service import IngestOptions, IngestService


@dataclass(frozen=True)
class DriftRecord:
    path: str
    status: str
    reasons: list[str] = field(default_factory=list)
    tracked_chunk_count: int = 0
    vector_chunk_count: int = 0


@dataclass(frozen=True)
class VerifyResult:
    target_path: str
    checked_paths: int
    drifted: list[DriftRecord]

    @property
    def ok(self) -> bool:
        return not self.drifted


@dataclass(frozen=True)
class RepairResult:
    repaired: int
    removed: int
    failed: int
    drifted: list[DriftRecord]


class ReindexIntegrityService:
    """Verify and repair drift between file hashes and vector rows."""

    def __init__(self, ingest_service: IngestService):
        self.ingest_service = ingest_service
        self.vector_store = ingest_service.vector_store
        self.file_hash_store = ingest_service.file_hash_store

    def verify(self, target_path: Path, options: IngestOptions) -> VerifyResult:
        target_path = Path(target_path).resolve()
        current_files = {
            str(path.resolve()): path.resolve()
            for path in self.ingest_service.collect_files(target_path, options)
            if not self.ingest_service.is_hidden(path, options)
        }
        tracked_paths = {
            str(Path(path).resolve()): Path(path).resolve()
            for path in self.file_hash_store.get_all_tracked_paths()
            if self._is_within_target(Path(path), target_path)
        }
        all_paths = sorted(set(current_files) | set(tracked_paths))

        drifted: list[DriftRecord] = []
        for path_str in all_paths:
            path = current_files.get(path_str) or tracked_paths.get(path_str) or Path(path_str)
            record = self.file_hash_store.get_record(path_str)
            vector_count = self.vector_store.count_by_path(path_str)
            reasons: list[str] = []
            status = "ok"

            if not path.exists():
                status = "missing"
                reasons.append("file_missing")
            if record is None:
                status = "drifted"
                reasons.append("hash_missing")
            elif path.exists():
                needs_update, _ = self.file_hash_store.needs_update(path)
                if needs_update:
                    status = "drifted"
                    reasons.append("hash_stale")
            tracked_chunk_count = int(record.chunk_count) if record is not None else 0
            if tracked_chunk_count != vector_count:
                status = "drifted"
                reasons.append("vector_count_mismatch")

            if status != "ok":
                drifted.append(
                    DriftRecord(
                        path=path_str,
                        status=status,
                        reasons=reasons,
                        tracked_chunk_count=tracked_chunk_count,
                        vector_chunk_count=vector_count,
                    )
                )

        return VerifyResult(
            target_path=str(target_path),
            checked_paths=len(all_paths),
            drifted=drifted,
        )

    def repair(self, drifted: list[DriftRecord], options: IngestOptions) -> RepairResult:
        repaired = 0
        removed = 0
        failed = 0
        for item in drifted:
            path = Path(item.path)
            try:
                if not path.exists():
                    removed += self.vector_store.delete_by_path(item.path)
                    if self.file_hash_store.remove_path(item.path):
                        removed += 1
                    continue
                self.vector_store.delete_by_path(item.path)
                self.file_hash_store.remove_path(item.path)
                self.ingest_service.ingest_path(
                    path,
                    IngestOptions(
                        supported_extensions=options.supported_extensions,
                        recursive=False,
                        skip_hidden=options.skip_hidden,
                        trusted_root=options.trusted_root,
                        incremental=False,
                        force=True,
                        max_chunk_size=options.max_chunk_size,
                        overlap=options.overlap,
                        continue_on_error=False,
                    ),
                )
                repaired += 1
            except Exception:
                failed += 1
        return RepairResult(repaired=repaired, removed=removed, failed=failed, drifted=drifted)

    @staticmethod
    def _is_within_target(path: Path, target_path: Path) -> bool:
        try:
            path.resolve().relative_to(target_path.resolve())
            return True
        except ValueError:
            return False
