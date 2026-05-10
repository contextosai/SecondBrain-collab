"""SQLite-backed CodebaseIndex — persistent store for files and symbols."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from brain.codebase.models import CodebaseFile, CodebaseSymbol, SymbolKind

log = logging.getLogger(__name__)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS codebase_files (
    path TEXT PRIMARY KEY,
    language TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    line_count INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    module_dotted TEXT,
    docstring TEXT,
    summary TEXT,
    indexed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_codebase_files_module
    ON codebase_files(module_dotted);

CREATE TABLE IF NOT EXISTS codebase_symbols (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT NOT NULL,
    name TEXT NOT NULL,
    qualified_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    parent_qualified TEXT,
    signature TEXT,
    docstring TEXT,
    is_public INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY(file_path) REFERENCES codebase_files(path) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_codebase_symbols_name
    ON codebase_symbols(name);
CREATE INDEX IF NOT EXISTS idx_codebase_symbols_qualified
    ON codebase_symbols(qualified_name);
CREATE INDEX IF NOT EXISTS idx_codebase_symbols_file
    ON codebase_symbols(file_path);
CREATE INDEX IF NOT EXISTS idx_codebase_symbols_kind
    ON codebase_symbols(kind);
"""


@dataclass
class IndexStats:
    """Snapshot of what's in the index."""

    file_count: int
    symbol_count: int
    last_indexed_at: Optional[str]
    by_kind: dict[str, int]


@dataclass
class SymbolSearchHit:
    """A search result: symbol + its file path."""

    symbol: CodebaseSymbol
    file_path: str


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc).lower():
            raise
        log.debug("Codebase index opened while journal mode was locked: %s", exc)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(_SCHEMA)
    return conn


class CodebaseIndex:
    """Persistent index of files and symbols."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._conn = _connect(self.db_path)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "CodebaseIndex":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ── writes ──────────────────────────────────────────────────────────

    def upsert_file(self, file: CodebaseFile) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO codebase_files
                    (path, language, size_bytes, line_count, sha256,
                     module_dotted, docstring, summary, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    language = excluded.language,
                    size_bytes = excluded.size_bytes,
                    line_count = excluded.line_count,
                    sha256 = excluded.sha256,
                    module_dotted = excluded.module_dotted,
                    docstring = excluded.docstring,
                    summary = COALESCE(excluded.summary, codebase_files.summary),
                    indexed_at = excluded.indexed_at
                """,
                (
                    file.path,
                    file.language,
                    file.size_bytes,
                    file.line_count,
                    file.sha256,
                    file.module_dotted,
                    file.docstring,
                    file.summary,
                    file.indexed_at.isoformat(),
                ),
            )

    def replace_symbols(self, file_path: str, symbols: Iterable[CodebaseSymbol]) -> None:
        """Atomically replace all symbols for a file."""
        with self._conn:
            self._conn.execute(
                "DELETE FROM codebase_symbols WHERE file_path = ?",
                (file_path,),
            )
            self._conn.executemany(
                """
                INSERT INTO codebase_symbols
                    (file_path, name, qualified_name, kind, line_start, line_end,
                     parent_qualified, signature, docstring, is_public)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        s.file_path,
                        s.name,
                        s.qualified_name,
                        s.kind.value if isinstance(s.kind, SymbolKind) else str(s.kind),
                        s.line_start,
                        s.line_end,
                        s.parent_qualified,
                        s.signature,
                        s.docstring,
                        1 if s.is_public else 0,
                    )
                    for s in symbols
                ],
            )

    def set_summary(self, file_path: str, summary: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE codebase_files SET summary = ? WHERE path = ?",
                (summary, file_path),
            )

    def delete_file(self, file_path: str) -> None:
        with self._conn:
            self._conn.execute(
                "DELETE FROM codebase_files WHERE path = ?",
                (file_path,),
            )

    def known_paths(self) -> set[str]:
        rows = self._conn.execute("SELECT path FROM codebase_files").fetchall()
        return {row["path"] for row in rows}

    def file_sha(self, path: str) -> Optional[str]:
        row = self._conn.execute(
            "SELECT sha256 FROM codebase_files WHERE path = ?",
            (path,),
        ).fetchone()
        return row["sha256"] if row else None

    # ── reads ───────────────────────────────────────────────────────────

    def get_file(self, path: str) -> Optional[CodebaseFile]:
        row = self._conn.execute(
            "SELECT * FROM codebase_files WHERE path = ?",
            (path,),
        ).fetchone()
        return _row_to_file(row) if row else None

    def search_symbols(
        self,
        query: str,
        *,
        kind: Optional[str] = None,
        limit: int = 25,
    ) -> list[SymbolSearchHit]:
        """Substring search over symbol name + qualified_name."""
        like = f"%{query}%"
        sql = """
            SELECT * FROM codebase_symbols
            WHERE (name LIKE ? OR qualified_name LIKE ?)
        """
        params: list[object] = [like, like]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY is_public DESC, name LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [SymbolSearchHit(symbol=_row_to_symbol(r), file_path=r["file_path"]) for r in rows]

    def symbols_for_file(
        self,
        file_path: str,
        *,
        public_only: bool = False,
        limit: int = 100,
    ) -> list[CodebaseSymbol]:
        sql = "SELECT * FROM codebase_symbols WHERE file_path = ?"
        params: list[object] = [file_path]
        if public_only:
            sql += " AND is_public = 1"
        sql += " ORDER BY line_start LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_symbol(r) for r in rows]

    def find_symbol_exact(self, qualified_name: str) -> Optional[SymbolSearchHit]:
        row = self._conn.execute(
            "SELECT * FROM codebase_symbols WHERE qualified_name = ? LIMIT 1",
            (qualified_name,),
        ).fetchone()
        if row is None:
            return None
        return SymbolSearchHit(symbol=_row_to_symbol(row), file_path=row["file_path"])

    def stats(self) -> IndexStats:
        files = self._conn.execute(
            "SELECT COUNT(*) AS c, MAX(indexed_at) AS last FROM codebase_files"
        ).fetchone()
        symbols = self._conn.execute("SELECT COUNT(*) AS c FROM codebase_symbols").fetchone()
        kinds = self._conn.execute(
            "SELECT kind, COUNT(*) AS c FROM codebase_symbols GROUP BY kind"
        ).fetchall()
        return IndexStats(
            file_count=files["c"] or 0,
            symbol_count=symbols["c"] or 0,
            last_indexed_at=files["last"],
            by_kind={r["kind"]: r["c"] for r in kinds},
        )


# ── row converters ──────────────────────────────────────────────────────


def _row_to_file(row: sqlite3.Row) -> CodebaseFile:
    indexed_at = row["indexed_at"]
    try:
        dt = datetime.fromisoformat(indexed_at)
    except (TypeError, ValueError):
        dt = datetime.now(timezone.utc)
    return CodebaseFile(
        path=row["path"],
        language=row["language"],
        size_bytes=row["size_bytes"],
        line_count=row["line_count"],
        sha256=row["sha256"],
        module_dotted=row["module_dotted"],
        docstring=row["docstring"],
        summary=row["summary"],
        indexed_at=dt,
    )


def _row_to_symbol(row: sqlite3.Row) -> CodebaseSymbol:
    try:
        kind = SymbolKind(row["kind"])
    except ValueError:
        kind = SymbolKind.FUNCTION
    return CodebaseSymbol(
        file_path=row["file_path"],
        name=row["name"],
        qualified_name=row["qualified_name"],
        kind=kind,
        line_start=row["line_start"],
        line_end=row["line_end"],
        parent_qualified=row["parent_qualified"],
        signature=row["signature"],
        docstring=row["docstring"],
        is_public=bool(row["is_public"]),
    )
