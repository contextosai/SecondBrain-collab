"""Database migration runner for SecondBrain."""

import re
import sqlite3
from pathlib import Path
from typing import Optional

from .connection import get_connection


class Migrator:
    """Simple numbered SQL migration runner."""

    def __init__(self, db_path: Path, migrations_dir: Optional[Path] = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        if migrations_dir is None:
            migrations_dir = Path(__file__).parent / "migrations"
        self.migrations_dir = Path(migrations_dir)

    def _ensure_migrations_table(self, conn: sqlite3.Connection) -> None:
        """Create the migrations tracking table if it doesn't exist."""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS _migrations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version INTEGER NOT NULL UNIQUE,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.commit()

    def _get_applied_versions(self, conn: sqlite3.Connection) -> set[int]:
        """Get the set of already applied migration versions."""
        cursor = conn.execute("SELECT version FROM _migrations ORDER BY version")
        return {row[0] for row in cursor.fetchall()}

    def _get_pending_migrations(self) -> list[tuple[int, str, Path]]:
        """
        Get list of pending migrations.

        Returns list of (version, name, path) tuples sorted by version.
        """
        if not self.migrations_dir.exists():
            return []

        migrations = []
        pattern = re.compile(r"^(\d{3})_(.+)\.sql$")

        for sql_file in sorted(self.migrations_dir.glob("*.sql")):
            match = pattern.match(sql_file.name)
            if match:
                version = int(match.group(1))
                name = match.group(2)
                migrations.append((version, name, sql_file))

        return sorted(migrations, key=lambda x: x[0])

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
            (table_name,),
        ).fetchone()
        return row is not None

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
        rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {str(row[1]) for row in rows}

    def _ensure_column(
        self,
        conn: sqlite3.Connection,
        *,
        table_name: str,
        column_name: str,
        column_def: str,
    ) -> bool:
        if not self._table_exists(conn, table_name):
            return False
        columns = self._table_columns(conn, table_name)
        if column_name in columns:
            return False
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_def}")
        return True

    def _repair_legacy_schema(self, conn: sqlite3.Connection) -> list[str]:
        """Repair known legacy-schema drift not captured by immutable migrations."""
        repairs: list[str] = []
        targets = (
            ("working_memory", "updated_at", "TEXT NOT NULL DEFAULT (datetime('now'))"),
            ("episodes", "updated_at", "TEXT NOT NULL DEFAULT (datetime('now'))"),
            ("episodic_events", "updated_at", "TEXT NOT NULL DEFAULT (datetime('now'))"),
            ("long_term_memories", "updated_at", "TEXT NOT NULL DEFAULT (datetime('now'))"),
            ("memory_links", "updated_at", "TEXT NOT NULL DEFAULT (datetime('now'))"),
            ("decision_records", "actor_type", "TEXT NOT NULL DEFAULT 'user'"),
            ("decision_records", "actor_id", "TEXT NOT NULL DEFAULT ''"),
        )
        for table_name, column_name, column_def in targets:
            changed = self._ensure_column(
                conn,
                table_name=table_name,
                column_name=column_name,
                column_def=column_def,
            )
            if changed:
                repairs.append(f"repair:{table_name}.{column_name}")
        repairs.extend(self._repair_background_session_kernel(conn))
        if repairs:
            conn.commit()
        return repairs

    def _repair_background_session_kernel(self, conn: sqlite3.Connection) -> list[str]:
        """Repair runtime DBs whose ledger predates the durable-session kernel schema."""
        if self.migrations_dir.name != "runtime":
            return []
        if not self._table_exists(conn, "background_agent_sessions"):
            return []

        repairs: list[str] = []
        targets = (
            ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
            ("max_retries", "INTEGER NOT NULL DEFAULT 0"),
            ("expires_at", "TEXT"),
            ("parent_session_id", "TEXT"),
            ("branch_source_event_id", "INTEGER"),
            ("branch_resume_cursor", "TEXT"),
        )
        for column_name, column_def in targets:
            changed = self._ensure_column(
                conn,
                table_name="background_agent_sessions",
                column_name=column_name,
                column_def=column_def,
            )
            if changed:
                repairs.append(f"repair:background_agent_sessions.{column_name}")

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_background_agent_sessions_expiry
            ON background_agent_sessions(expires_at)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_background_agent_sessions_parent
            ON background_agent_sessions(parent_session_id, updated_at DESC)
            """
        )

        if not self._table_exists(conn, "background_agent_artifacts"):
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS background_agent_artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    uri TEXT NOT NULL,
                    media_type TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES background_agent_sessions(session_id),
                    UNIQUE(session_id, artifact_type, uri)
                )
                """
            )
            repairs.append("repair:background_agent_artifacts")
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_background_agent_artifacts_session
            ON background_agent_artifacts(session_id, created_at DESC)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_background_agent_artifacts_type
            ON background_agent_artifacts(artifact_type, created_at DESC)
            """
        )
        cursor = conn.execute(
            """
            UPDATE _migrations
            SET name = ?
            WHERE version = ? AND name != ?
            """,
            ("background_session_kernel", 10, "background_session_kernel"),
        )
        if int(getattr(cursor, "rowcount", 0) or 0) > 0:
            repairs.append("repair:_migrations.010_background_session_kernel")
        return repairs

    def migrate(self) -> list[str]:
        """
        Run all pending migrations.

        Returns list of applied migration names.
        """
        applied = []

        with get_connection(self.db_path) as conn:
            self._ensure_migrations_table(conn)
            applied_versions = self._get_applied_versions(conn)

            for version, name, sql_path in self._get_pending_migrations():
                if version in applied_versions:
                    continue

                # Read and execute the migration
                sql = sql_path.read_text(encoding="utf-8")
                conn.executescript(sql)

                # Record the migration
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO _migrations (version, name) VALUES (?, ?)",
                    (version, name),
                )
                conn.commit()

                if int(getattr(cursor, "rowcount", 0) or 0) > 0:
                    applied.append(f"{version:03d}_{name}")

            applied.extend(self._repair_legacy_schema(conn))

        return applied

    def status(self) -> dict:
        """
        Get migration status.

        Returns dict with 'applied', 'pending', and 'current_version'.
        """
        with get_connection(self.db_path) as conn:
            self._ensure_migrations_table(conn)
            applied_versions = self._get_applied_versions(conn)

        all_migrations = self._get_pending_migrations()
        applied = []
        pending = []

        for version, name, _ in all_migrations:
            full_name = f"{version:03d}_{name}"
            if version in applied_versions:
                applied.append(full_name)
            else:
                pending.append(full_name)

        return {
            "applied": applied,
            "pending": pending,
            "current_version": max(applied_versions) if applied_versions else 0,
            "latest_version": all_migrations[-1][0] if all_migrations else 0,
        }


def run_migrations(db_path: Path, migrations_dir: Optional[Path] = None) -> list[str]:
    """Convenience function to run migrations."""
    if migrations_dir is None:
        from .topology import run_domain_migrations

        return run_domain_migrations(db_path)
    migrator = Migrator(db_path, migrations_dir)
    return migrator.migrate()
