"""Withdraw what the earlier versions of an edited file left behind.

`sb ingest` files a copy of each note and remembers the facts in it. For an edited
note it filed a second copy beside the first and kept both sets of facts, so "the
launch is on 2 February" went on competing with "the launch is on 9 March".
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from brain.ingest.artifact_store import ArtifactStore
from brain.ingest.models import CaptureStatus
from brain.memory import MemoryStore
from brain.memory.store import FORGET_SOURCE_CHANGED

if TYPE_CHECKING:
    from brain.ingest.capture_store import CaptureStore
    from brain.state.event_log import EventLog
    from brain.state.file_hashes import FileHashStore
    from brain.state.vector_store import VectorStore


@dataclass
class Withdrawn:
    """What happened to the copies filed for earlier versions."""

    trashed: int = 0
    kept_edited: int = 0


def withdraw_earlier_versions(
    source: Path,
    *,
    current_capture_id: str,
    capture_store: CaptureStore,
    event_log: EventLog | None,
    file_hash_store: FileHashStore,
    vector_store: VectorStore | None,
    vault_root: Path,
) -> Withdrawn:
    """Leave *current_capture_id* as the only version of *source* in use.

    Nothing the user wrote is deleted. Captures keep the text of every version,
    memories are marked forgotten, and filed copies go to the vault's `.trash`.
    """
    outcome = Withdrawn()
    if event_log is None:  # the log is what knows the earlier versions
        return outcome
    history = [json.loads(row["metadata"] or "{}") for row in event_log.get_ingests_of(str(source))]
    earlier = [
        entry for entry in history if entry.get("capture_id") not in (None, current_capture_id)
    ]
    if not earlier:
        return outcome

    artifacts = ArtifactStore(capture_store.db_path)
    memories = MemoryStore(capture_store.db_path)
    for entry in earlier:
        capture_id = entry["capture_id"]
        artifacts.delete_capture(capture_id)
        memories.source_evidence_delete_capture(capture_id)
        # Otherwise changing a note back would look like a duplicate of this version.
        capture_store.update_status(capture_id, CaptureStatus.REPLACED)

    # A fact stays while any note still states it, be it the new version of this one
    # or a different note. It is remembered once, under whichever came first.
    for entry in earlier:
        for memory in memories.ltm_from_capture(entry["capture_id"]):
            if not (memory.is_forgotten or memory.pinned or artifacts.states(memory.content)):
                memories.ltm_forget(memory.memory_id, reason=FORGET_SOURCE_CHANGED)

    for entry in earlier:
        for relative in [entry.get("vault_path"), *(entry.get("related_vault_paths") or [])]:
            copy = vault_root / relative if relative else None
            if copy is None or not copy.is_file():
                continue
            if _edited_since_filed(copy, file_hash_store):
                outcome.kept_edited += 1
                continue
            _move_to_trash(copy, vault_root)
            if vector_store is not None:
                vector_store.delete_by_path(str(copy))
            file_hash_store.remove_path(str(copy.resolve()))
            outcome.trashed += 1
    return outcome


def _edited_since_filed(copy: Path, file_hash_store: FileHashStore) -> bool:
    """Whether the user may have worked in *copy*. Without a record, assume so."""
    record = file_hash_store.get_record(str(copy.resolve()))
    return record is None or record.content_hash != file_hash_store.compute_hash(copy)


def _move_to_trash(copy: Path, vault_root: Path) -> None:
    trash = vault_root / ".trash"  # Obsidian's own, which every reader here skips
    trash.mkdir(exist_ok=True)
    target = trash / copy.name
    if target.exists():
        target = trash / f"{copy.stem}_{copy.stat().st_mtime_ns}{copy.suffix}"
    copy.rename(target)
