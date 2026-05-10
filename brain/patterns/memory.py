"""Conversation memory for agent patterns.

``ConversationMemory`` stores (task, answer) pairs across pattern runs so that
agents can refer back to previous interactions — without coupling patterns to a
specific database or embedding model.

Two storage backends:

* **In-memory** (default) — ephemeral; useful for a single session or testing.
* **SQLite** — persistent across process restarts; pass ``db_path`` to enable.

Injection into patterns::

    from brain.patterns import RAGAgent
    from brain.patterns.memory import ConversationMemory

    mem = ConversationMemory(max_recent=20)

    # After each run, store the interaction
    result = agent.run("What is OAuth2?")
    mem.add("What is OAuth2?", result.answer)

    # Inject memory as an additional retrieval source
    def retriever(query: str, top_k: int = 3) -> list[str]:
        memory_hits = mem.search(query, top_k=2)
        corpus_hits = my_corpus_retriever(query, top_k=top_k - len(memory_hits))
        return memory_hits + corpus_hits

    rag = RAGAgent(retriever=retriever)

    # Or build the memory-augmented retriever in one line
    mem_retriever = mem.as_retriever(base_retriever=my_corpus_retriever, memory_weight=2)
    rag = RAGAgent(retriever=mem_retriever)
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

# Type alias matching the RAGAgent Retriever signature
Retriever = Callable[[str, int], list[str]]


@dataclass
class MemoryEntry:
    """A single stored interaction.

    Attributes:
        task: The task/question asked.
        answer: The agent's answer.
        timestamp: Unix timestamp when the entry was created.
        metadata: Arbitrary extra data (e.g. pattern name, provider).
    """

    task: str
    answer: str
    timestamp: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_text(self) -> str:
        """Return a plain-text representation for use as a retrieval chunk."""
        return f"Q: {self.task}\nA: {self.answer}"


class ConversationMemory:
    """Stores agent interactions and retrieves relevant past context.

    Args:
        max_recent: Maximum number of entries to keep in the in-memory buffer.
            Older entries are evicted (FIFO). Does not affect SQLite storage.
        db_path: If set, persist entries to this SQLite database file.
            Entries survive process restarts and are loaded on init.
        table: SQLite table name (default: ``"pattern_memory"``).
    """

    def __init__(
        self,
        max_recent: int = 50,
        db_path: str | Path | None = None,
        table: str = "pattern_memory",
    ) -> None:
        self.max_recent = max_recent
        self._entries: list[MemoryEntry] = []
        self._db_path = Path(db_path) if db_path else None
        self._table = table

        if self._db_path is not None:
            self._init_db()
            self._load_from_db()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def add(
        self,
        task: str,
        answer: str,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryEntry:
        """Store a task → answer interaction.

        Args:
            task: The question or instruction that was run.
            answer: The agent's final answer.
            metadata: Optional extra data attached to the entry.

        Returns:
            The created ``MemoryEntry``.
        """
        entry = MemoryEntry(task=task, answer=answer, metadata=metadata or {})
        self._entries.append(entry)

        # Evict oldest entries beyond the buffer limit
        if len(self._entries) > self.max_recent:
            self._entries = self._entries[-self.max_recent :]

        if self._db_path is not None:
            self._persist(entry)

        return entry

    def recent(self, n: int | None = None) -> list[MemoryEntry]:
        """Return the most recent *n* entries (newest last).

        Args:
            n: Number of entries to return. Defaults to all buffered entries.

        Returns:
            List of ``MemoryEntry`` objects, oldest first.
        """
        entries = self._entries
        if n is not None:
            entries = entries[-n:]
        return list(entries)

    def search(self, query: str, top_k: int = 3) -> list[str]:
        """Simple keyword search over stored entries.

        Scores each entry by how many query words appear in the task + answer
        text (case-insensitive). Returns the top-k matching plain-text chunks.

        Args:
            query: The search query.
            top_k: Maximum number of results to return.

        Returns:
            List of plain-text chunks (``"Q: ...\\nA: ..."``) ranked by relevance.
        """
        if not self._entries:
            return []

        words = set(query.lower().split())
        scored: list[tuple[float, MemoryEntry]] = []
        for entry in self._entries:
            text = (entry.task + " " + entry.answer).lower()
            score = sum(1 for w in words if w in text)
            if score > 0:
                scored.append((score, entry))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [e.to_text() for _, e in scored[:top_k]]

    def as_retriever(
        self,
        base_retriever: Retriever | None = None,
        memory_weight: int = 1,
    ) -> Retriever:
        """Return a retriever that combines memory hits with an optional base retriever.

        Memory results are prepended to the base retriever's results. The total
        number of results is still bounded by ``top_k``.

        Args:
            base_retriever: Optional corpus retriever to call after memory lookup.
            memory_weight: How many of the ``top_k`` slots to reserve for memory
                hits (default: 1). The rest go to ``base_retriever``.

        Returns:
            A ``Retriever`` callable matching the ``(query, top_k) -> list[str]`` signature.

        Example::

            retriever = mem.as_retriever(base_retriever=corpus_fn, memory_weight=2)
            rag = RAGAgent(retriever=retriever)
        """

        def _retriever(query: str, top_k: int = 3) -> list[str]:
            mem_hits = self.search(query, top_k=memory_weight)
            remaining = max(0, top_k - len(mem_hits))
            base_hits: list[str] = []
            if base_retriever is not None and remaining > 0:
                try:
                    base_hits = base_retriever(query, remaining)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("ConversationMemory: base_retriever raised: %s", exc)
            return mem_hits + base_hits

        return _retriever

    def clear(self) -> None:
        """Remove all in-memory entries. Does not clear the SQLite database."""
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)

    def __repr__(self) -> str:
        return f"ConversationMemory(entries={len(self._entries)}, db={self._db_path})"

    # ------------------------------------------------------------------
    # SQLite persistence
    # ------------------------------------------------------------------

    def _init_db(self) -> None:
        assert self._db_path is not None
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {self._table} (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    task      TEXT NOT NULL,
                    answer    TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    metadata  TEXT NOT NULL DEFAULT '{{}}'
                )
            """)
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{self._table}_ts ON {self._table}(timestamp)"
            )

    def _connect(self) -> sqlite3.Connection:
        assert self._db_path is not None
        conn = sqlite3.connect(str(self._db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _persist(self, entry: MemoryEntry) -> None:
        import json

        try:
            with self._connect() as conn:
                sql = (
                    f"INSERT INTO {self._table}"
                    " (task, answer, timestamp, metadata) VALUES (?,?,?,?)"
                )
                conn.execute(
                    sql, (entry.task, entry.answer, entry.timestamp, json.dumps(entry.metadata))
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("ConversationMemory: failed to persist entry: %s", exc)

    def _load_from_db(self) -> None:
        import json

        try:
            with self._connect() as conn:
                rows = conn.execute(
                    f"SELECT task, answer, timestamp, metadata FROM {self._table} "
                    f"ORDER BY timestamp ASC LIMIT ?",
                    (self.max_recent,),
                ).fetchall()
            for task, answer, ts, meta_json in rows:
                try:
                    meta = json.loads(meta_json)
                except Exception:  # noqa: BLE001
                    meta = {}
                self._entries.append(
                    MemoryEntry(task=task, answer=answer, timestamp=ts, metadata=meta)
                )
            logger.debug(
                "ConversationMemory: loaded %d entries from %s",
                len(self._entries),
                self._db_path,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("ConversationMemory: failed to load from db: %s", exc)
