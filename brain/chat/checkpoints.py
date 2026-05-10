"""File-edit checkpoint store for the chat REPL /undo command."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class FileCheckpoint:
    """A snapshot of a file before it was modified."""

    path: Path
    content: Optional[bytes]  # None means the file did not exist
    existed: bool


@dataclass
class CheckpointBatch:
    """A group of file snapshots taken before a single tool action."""

    files: list[FileCheckpoint] = field(default_factory=list)
    description: str = ""


class CheckpointStore:
    """Stack-based checkpoint store scoped to a chat session."""

    def __init__(self, max_batches: int = 20) -> None:
        self._stack: list[CheckpointBatch] = []
        self._max = max_batches

    def snapshot(self, paths: list[Path], description: str = "") -> None:
        """Take a snapshot of the listed files before they are modified."""
        batch = CheckpointBatch(description=description)
        for p in paths:
            p = Path(p)
            if p.is_file():
                batch.files.append(FileCheckpoint(path=p, content=p.read_bytes(), existed=True))
            else:
                batch.files.append(FileCheckpoint(path=p, content=None, existed=False))
        if batch.files:
            self._stack.append(batch)
            if len(self._stack) > self._max:
                self._stack.pop(0)

    def undo(self) -> CheckpointBatch | None:
        """Restore the most recent checkpoint batch. Returns the batch or None."""
        if not self._stack:
            return None
        batch = self._stack.pop()
        for cp in batch.files:
            if cp.existed and cp.content is not None:
                cp.path.parent.mkdir(parents=True, exist_ok=True)
                cp.path.write_bytes(cp.content)
            elif not cp.existed and cp.path.exists():
                cp.path.unlink()
        return batch

    @property
    def depth(self) -> int:
        return len(self._stack)

    def clear(self) -> None:
        self._stack.clear()
