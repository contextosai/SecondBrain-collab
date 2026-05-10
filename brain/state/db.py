"""Thread-safe SQLite database connection and write queue management."""

from __future__ import annotations

import atexit
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

__all__ = [
    "get_connection",
    "WriteQueue",
    "WriteTask",
    "get_write_queue",
    "reset_write_queue",
]


class _ManagedConnection:
    """Wraps a sqlite3.Connection so ``with get_connection(...)`` closes it on exit.

    Preserves the commit-on-success / rollback-on-error behaviour of
    ``sqlite3.Connection.__exit__`` and additionally closes the connection.
    """

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    # Proxy attribute access to the underlying connection
    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def __enter__(self) -> sqlite3.Connection:
        return self._conn

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()


def _open_connection(db_path: Path | str, wal_mode: bool = True) -> sqlite3.Connection:
    """Open a raw SQLite connection with optimal settings."""
    db_path = Path(db_path) if not isinstance(db_path, Path) else db_path
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)

    # Enable WAL mode for better concurrent read/write performance
    if wal_mode:
        conn.execute("PRAGMA journal_mode=WAL")

    # Recommended pragmas for performance and safety
    conn.execute("PRAGMA synchronous=NORMAL")  # Good balance of safety/speed
    conn.execute("PRAGMA busy_timeout=30000")  # 30s timeout on lock

    return conn


def get_connection(db_path: Path, wal_mode: bool = True) -> _ManagedConnection:
    """
    Get a SQLite connection with optimal settings.

    The returned object can be used as a context manager that **closes** the
    connection on exit (unlike a bare ``sqlite3.Connection`` which only
    commits/rolls back).  It also proxies attribute access so it can be used
    directly as a connection object.

    Args:
        db_path: Path to the database file
        wal_mode: Whether to enable WAL mode (recommended for concurrency)

    Returns:
        Configured SQLite connection wrapper
    """
    return _ManagedConnection(_open_connection(db_path, wal_mode))


@dataclass
class WriteTask:
    """A database write task to be executed by the write queue."""

    sql: str
    params: tuple[Any, ...] = ()
    callback: Optional[Callable[[int | None, Exception | None], None]] = None
    is_many: bool = False  # True for executemany


class WriteQueue:
    """
    Thread-safe write queue for serializing SQLite writes.

    All writes go through a single background thread to prevent
    "database is locked" errors when multiple threads/subagents
    write concurrently.

    Read operations can still use direct connections (WAL allows
    concurrent reads).
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._queue: queue.Queue[WriteTask | None] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._lock = threading.Lock()
        self._metrics_lock = threading.Lock()
        self._metrics: dict[str, int] = {
            "enqueued": 0,
            "completed": 0,
            "errors": 0,
            "lock_retries": 0,
            "open_failures": 0,
            "max_depth": 0,
            "last_error": 0,
        }
        self._active_tasks = 0
        self._last_latency_ms = 0
        self._total_latency_ms = 0

    def start(self) -> None:
        """Start the background writer thread."""
        with self._lock:
            if self._started:
                return
            self._thread = threading.Thread(
                target=self._writer_loop,
                daemon=True,
                name="db-write-queue",
            )
            self._thread.start()
            self._started = True

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the background writer thread."""
        with self._lock:
            if not self._started:
                return
            self._queue.put(None)  # Sentinel to stop the loop
            if self._thread:
                self._thread.join(timeout=timeout)
            self._started = False
            self._thread = None

    def execute(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        callback: Optional[Callable[[int | None, Exception | None], None]] = None,
    ) -> None:
        """
        Queue a write operation for execution.

        Args:
            sql: SQL statement to execute
            params: Parameters for the SQL statement
            callback: Optional callback(lastrowid, error) called after execution
        """
        self._ensure_started()
        task = WriteTask(sql=sql, params=params, callback=callback)
        self._queue.put(task)
        self._record_enqueue()

    def execute_many(
        self,
        sql: str,
        params_list: list[tuple[Any, ...]],
        callback: Optional[Callable[[int | None, Exception | None], None]] = None,
    ) -> None:
        """
        Queue a batch write operation.

        Args:
            sql: SQL statement to execute for each param tuple
            params_list: List of parameter tuples
            callback: Optional callback called after execution
        """
        self._ensure_started()
        for params in params_list:
            task = WriteTask(sql=sql, params=params, callback=callback, is_many=True)
            self._queue.put(task)
            self._record_enqueue()

    def execute_sync(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        timeout: float = 30.0,
    ) -> int | None:
        """
        Execute a write and wait for completion.

        Returns:
            lastrowid from the insert, or None on error

        Raises:
            Exception: If the write fails
        """
        result_queue: queue.Queue[tuple[int | None, Exception | None]] = queue.Queue()

        def callback(lastrowid: int | None, error: Exception | None) -> None:
            result_queue.put((lastrowid, error))

        self.execute(sql, params, callback)

        try:
            lastrowid, error = result_queue.get(timeout=timeout)
            if error:
                raise error
            return lastrowid
        except queue.Empty:
            raise TimeoutError(f"Write operation timed out after {timeout}s")

    def flush(self, timeout: float = 30.0) -> None:
        """Wait for all queued writes to complete."""
        done_event = threading.Event()

        def signal_done(_: Any, __: Any) -> None:
            done_event.set()

        # Queue a no-op to mark the end of current queue
        self.execute("SELECT 1", callback=signal_done)
        if not done_event.wait(timeout=timeout):
            raise TimeoutError(f"Flush timed out after {timeout}s")

    def snapshot(self) -> dict[str, int]:
        """Return current queue and lock metrics for diagnostics."""
        with self._metrics_lock:
            out = dict(self._metrics)
            out["queue_depth"] = self._queue.qsize()
            out["inflight"] = int(self._active_tasks)
            out["last_latency_ms"] = int(self._last_latency_ms)
            completed = int(self._metrics.get("completed", 0) or 0)
            out["avg_latency_ms"] = int(self._total_latency_ms / completed) if completed > 0 else 0
            return out

    def _record_enqueue(self) -> None:
        with self._metrics_lock:
            self._metrics["enqueued"] += 1
            current_depth = self._queue.qsize()
            if current_depth > self._metrics["max_depth"]:
                self._metrics["max_depth"] = current_depth

    def _ensure_started(self) -> None:
        """Ensure the writer thread is running."""
        if not self._started:
            self.start()

    def _writer_loop(self) -> None:
        """Background loop that processes write tasks."""
        conn: sqlite3.Connection | None = None
        last_lock_error: Exception | None = None
        for attempt in range(20):
            try:
                conn = get_connection(self.db_path, wal_mode=True)
                break
            except sqlite3.OperationalError as exc:
                last_lock_error = exc
                if "locked" not in str(exc).lower():
                    break
                with self._metrics_lock:
                    self._metrics["lock_retries"] += 1
                time.sleep(min(0.05 * (attempt + 1), 0.5))

        if conn is None:
            # Failed to acquire the DB after retries; flush queued tasks with error callbacks.
            with self._metrics_lock:
                self._metrics["open_failures"] += 1
            while True:
                task = self._queue.get()
                if task is None:
                    break
                if task.callback:
                    try:
                        task.callback(
                            None, last_lock_error or sqlite3.OperationalError("database is locked")
                        )
                    except Exception:
                        pass
            return

        try:
            while True:
                task = self._queue.get()

                if task is None:  # Sentinel to stop
                    break

                lastrowid: int | None = None
                error: Exception | None = None
                started_at = time.perf_counter()
                with self._metrics_lock:
                    self._active_tasks += 1

                try:
                    cursor = conn.execute(task.sql, task.params)
                    conn.commit()
                    lastrowid = cursor.lastrowid
                except Exception as exc:
                    error = exc
                    # Try to recover by rolling back
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                finally:
                    elapsed_ms = int((time.perf_counter() - started_at) * 1000)
                    with self._metrics_lock:
                        self._active_tasks = max(0, self._active_tasks - 1)
                        if error is None:
                            self._metrics["completed"] += 1
                        else:
                            self._metrics["errors"] += 1
                            self._metrics["last_error"] = 1
                        self._last_latency_ms = elapsed_ms
                        self._total_latency_ms += elapsed_ms

                if task.callback:
                    try:
                        task.callback(lastrowid, error)
                    except Exception:
                        pass  # Don't let callback errors crash the writer

        finally:
            conn.close()


# Global write queue instances keyed by database path (lazy-initialized)
_write_queues: dict[Path, WriteQueue] = {}
_write_queue_lock = threading.Lock()


def get_write_queue(db_path: Path) -> WriteQueue:
    """
    Get the global write queue instance for a database.

    Creates the queue on first access. Process-exit cleanup is registered once
    at module import so tests can reset queues without accumulating stale atexit
    callbacks for every temporary database path.
    """
    db_key = Path(db_path) if str(db_path) == ":memory:" else Path(db_path).resolve()

    with _write_queue_lock:
        queue_instance = _write_queues.get(db_key)
        if queue_instance is None:
            queue_instance = WriteQueue(db_key)
            queue_instance.start()
            _write_queues[db_key] = queue_instance
        return queue_instance


def reset_write_queue(db_path: Path | None = None) -> None:
    """Reset write queue(s) for testing."""
    target = (
        (Path(db_path) if str(db_path) == ":memory:" else Path(db_path).resolve())
        if db_path is not None
        else None
    )

    with _write_queue_lock:
        if target is None:
            for queue_instance in _write_queues.values():
                queue_instance.stop()
            _write_queues.clear()
            return

        queue_instance = _write_queues.pop(target, None)
        if queue_instance is not None:
            queue_instance.stop()


def _stop_all_write_queues_at_exit() -> None:
    reset_write_queue()


atexit.register(_stop_all_write_queues_at_exit)
