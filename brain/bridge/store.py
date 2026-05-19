"""File-backed task bridge.

Operations:
  - ``submit(envelope)`` — write a task file (atomic).
  - ``list_pending()`` — yield envelopes in priority + FIFO order.
  - ``claim(task_id)`` — move task to in-progress (used by a single
    worker to prevent double-processing).
  - ``complete(task_id, result)`` — write the result, archive the task.
  - ``read_result(task_id)`` — fetch a completed result envelope.
  - ``purge_archive(older_than_seconds)`` — housekeeping.

Concurrency note: this is designed for single-machine, single-worker
use. ``claim`` uses an atomic ``rename`` into an ``in_progress`` dir so
the operation is idempotent enough for a small fleet of pollers, but
true multi-worker dispatch should layer a real broker on top.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from brain.utils.atomic_write import atomic_write_json

from .envelope import ResultEnvelope, TaskEnvelope, parse_task_filename

_TASKS_DIRNAME = "tasks"
_INPROGRESS_DIRNAME = "in_progress"
_RESULTS_DIRNAME = "results"
_ARCHIVE_DIRNAME = "archive"


@dataclass(slots=True)
class BridgePaths:
    root: Path

    @property
    def tasks(self) -> Path:
        return self.root / _TASKS_DIRNAME

    @property
    def in_progress(self) -> Path:
        return self.root / _INPROGRESS_DIRNAME

    @property
    def results(self) -> Path:
        return self.root / _RESULTS_DIRNAME

    @property
    def archive(self) -> Path:
        return self.root / _ARCHIVE_DIRNAME

    def ensure(self) -> None:
        for p in (self.tasks, self.in_progress, self.results, self.archive):
            p.mkdir(parents=True, exist_ok=True)


class TaskBridge:
    """File-backed task envelope queue + result store."""

    def __init__(self, state_dir: Path, *, subdir: str = "bridge") -> None:
        self.paths = BridgePaths(Path(state_dir) / subdir)
        self.paths.ensure()

    # ── submission ────────────────────────────────────────────────────

    def submit(self, envelope: TaskEnvelope) -> Path:
        """Persist ``envelope`` as a new pending task. Returns the file path."""
        path = self.paths.tasks / envelope.filename()
        atomic_write_json(path, envelope.to_dict(), mode=0o644)
        return path

    # ── listing ───────────────────────────────────────────────────────

    def _read_envelope(self, path: Path) -> Optional[TaskEnvelope]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None
        try:
            return TaskEnvelope.from_dict(data)
        except (
            KeyError,
            TypeError,
            ValueError,
        ):  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None

    def list_pending(self) -> list[TaskEnvelope]:
        """Return pending envelopes in priority + FIFO (mtime) order."""
        entries: list[tuple[str, float, Path]] = []
        for p in self.paths.tasks.glob("*.task.json"):
            parsed = parse_task_filename(p.name)
            if parsed is None:
                continue
            try:
                mtime = p.stat().st_mtime
            except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
            entries.append((parsed[0], mtime, p))
        entries.sort()
        envelopes: list[TaskEnvelope] = []
        for _prefix, _mtime, path in entries:
            env = self._read_envelope(path)
            if env is not None:
                envelopes.append(env)
        return envelopes

    def find(self, task_id: str) -> Optional[TaskEnvelope]:
        """Look up a task by id across pending + in-progress dirs."""
        for base in (self.paths.tasks, self.paths.in_progress):
            for p in base.glob(f"*-{task_id}.task.json"):
                env = self._read_envelope(p)
                if env is not None:
                    return env
        return None

    # ── claim / complete ─────────────────────────────────────────────

    def _locate_task_path(self, task_id: str, base: Path) -> Optional[Path]:
        for p in base.glob(f"*-{task_id}.task.json"):
            return p
        return None

    def claim(self, task_id: str) -> Optional[TaskEnvelope]:
        """Atomically move the task into ``in_progress/``.

        Returns the envelope if successfully claimed, ``None`` if the
        task isn't pending (already claimed, completed, or unknown).
        """
        src = self._locate_task_path(task_id, self.paths.tasks)
        if src is None:
            return None
        dst = self.paths.in_progress / src.name
        try:
            # rename is atomic on POSIX; race-safe — only one caller wins.
            src.rename(dst)
        except FileNotFoundError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None
        return self._read_envelope(dst)

    def release(self, task_id: str) -> bool:
        """Undo a claim (move back from in_progress → tasks). Returns True if moved."""
        src = self._locate_task_path(task_id, self.paths.in_progress)
        if src is None:
            return False
        dst = self.paths.tasks / src.name
        try:
            src.rename(dst)
            return True
        except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return False

    def complete(self, task_id: str, result: ResultEnvelope) -> Path:
        """Write the result and archive the original task file.

        Safe to call whether the task is currently in pending or
        in_progress — both locations are scanned, and the originating
        envelope file is moved into ``archive/``.
        """
        # Write result first so consumers see the answer before the task
        # disappears from the queue.
        result_path = self.paths.results / result.filename()
        atomic_write_json(result_path, result.to_dict(), mode=0o644)

        for base in (self.paths.in_progress, self.paths.tasks):
            src = self._locate_task_path(task_id, base)
            if src is None:
                continue
            try:
                src.rename(self.paths.archive / src.name)
            except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
            break
        return result_path

    # ── result access ────────────────────────────────────────────────

    def read_result(self, task_id: str) -> Optional[ResultEnvelope]:
        path = self.paths.results / f"{task_id}.result.json"
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None
        try:
            return ResultEnvelope.from_dict(data)
        except (
            KeyError,
            TypeError,
            ValueError,
        ):  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None

    def list_results(self) -> list[ResultEnvelope]:
        results: list[ResultEnvelope] = []
        for p in sorted(self.paths.results.glob("*.result.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
            try:
                results.append(ResultEnvelope.from_dict(data))
            except (
                KeyError,
                TypeError,
                ValueError,
            ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
        return results

    # ── housekeeping ─────────────────────────────────────────────────

    def purge_archive(self, *, older_than_seconds: float = 7 * 24 * 3600) -> int:
        """Delete archived task files older than ``older_than_seconds``. Returns count."""
        cutoff = time.time() - older_than_seconds
        removed = 0
        for p in self.paths.archive.glob("*.task.json"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
        return removed

    # ── iteration helper ──────────────────────────────────────────────

    def iter_pending(self) -> Iterator[TaskEnvelope]:
        yield from self.list_pending()
