"""Tests for brain.kernel.sqlite_resilience.open_sqlite_with_wal_fallback."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import brain.kernel.sqlite_resilience as sr
from brain.kernel.sqlite_resilience import (
    SQLiteOpenResult,
    open_sqlite_with_wal_fallback,
)


# ---------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------


class TestHappyPath:
    def test_local_filesystem_uses_wal(self, tmp_path: Path):
        db = tmp_path / "happy.db"
        result = open_sqlite_with_wal_fallback(db)
        try:
            assert isinstance(result, SQLiteOpenResult)
            assert result.journal_mode == "wal"
            assert result.fell_back is False
            # Confirm via independent pragma read.
            row = result.connection.execute("PRAGMA journal_mode").fetchone()
            assert str(row[0]).lower() == "wal"
        finally:
            result.connection.close()

    def test_in_memory_short_circuit(self):
        result = open_sqlite_with_wal_fallback(":memory:")
        try:
            assert result.journal_mode == "memory"
            assert result.fell_back is False
        finally:
            result.connection.close()

    def test_connection_is_usable(self, tmp_path: Path):
        db = tmp_path / "use.db"
        result = open_sqlite_with_wal_fallback(db)
        try:
            result.connection.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
            result.connection.execute("INSERT INTO t (v) VALUES ('x')")
            result.connection.commit()
            assert result.connection.execute("SELECT v FROM t").fetchone() == ("x",)
        finally:
            result.connection.close()

    def test_preferred_mode_passthrough(self, tmp_path: Path):
        db = tmp_path / "delete.db"
        result = open_sqlite_with_wal_fallback(db, preferred_mode="delete")
        try:
            assert result.journal_mode == "delete"
            assert result.fell_back is False
        finally:
            result.connection.close()


# ---------------------------------------------------------------------------
# Fallback paths
# ---------------------------------------------------------------------------


class TestFallback:
    def test_locking_error_triggers_fallback(self, tmp_path: Path, monkeypatch):
        db = tmp_path / "nfs.db"
        calls = {"n": 0}

        real_set = sr._set_journal_mode

        def fake_set(conn, mode):
            calls["n"] += 1
            if mode == "wal":
                raise sqlite3.OperationalError("disk I/O error: locking protocol")
            return real_set(conn, mode)

        monkeypatch.setattr(sr, "_set_journal_mode", fake_set)
        result = open_sqlite_with_wal_fallback(db)
        try:
            assert result.fell_back is True
            assert result.journal_mode == "delete"
            assert calls["n"] == 2  # WAL attempt + DELETE fallback
        finally:
            result.connection.close()

    def test_unexpected_error_propagates(self, tmp_path: Path, monkeypatch):
        db = tmp_path / "weird.db"

        def fake_set(conn, mode):
            raise sqlite3.OperationalError("syntax error near 'WAL'")

        monkeypatch.setattr(sr, "_set_journal_mode", fake_set)
        with pytest.raises(sqlite3.OperationalError):
            open_sqlite_with_wal_fallback(db)

    def test_engine_silently_demotes_triggers_fallback(self, tmp_path: Path, monkeypatch):
        # Some engines silently report the previous journal mode when the
        # requested one isn't supported. The helper must notice and apply
        # the fallback explicitly so the caller's contract is honoured.
        db = tmp_path / "demote.db"

        real_set = sr._set_journal_mode

        def fake_set(conn, mode):
            if mode == "wal":
                # Pretend the engine accepted but actually stayed on DELETE.
                return "delete"
            return real_set(conn, mode)

        monkeypatch.setattr(sr, "_set_journal_mode", fake_set)
        result = open_sqlite_with_wal_fallback(db, fallback_mode="delete")
        try:
            assert result.fell_back is True
            assert result.journal_mode == "delete"
        finally:
            result.connection.close()


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------


class TestMisc:
    def test_accepts_string_path(self, tmp_path: Path):
        db = tmp_path / "s.db"
        result = open_sqlite_with_wal_fallback(str(db))
        try:
            assert result.journal_mode == "wal"
        finally:
            result.connection.close()

    def test_locking_error_message_variants(self):
        assert sr._is_locking_error(sqlite3.OperationalError("database is locked"))
        assert sr._is_locking_error(sqlite3.OperationalError("Disk I/O Error"))
        assert sr._is_locking_error(sqlite3.OperationalError("unable to open database file"))
        assert not sr._is_locking_error(sqlite3.OperationalError("no such column: x"))

    def test_timeout_forwarded(self, tmp_path: Path):
        db = tmp_path / "t.db"
        result = open_sqlite_with_wal_fallback(db, timeout=1.0)
        try:
            # busy_timeout is set in milliseconds; SQLite reports it back.
            row = result.connection.execute("PRAGMA busy_timeout").fetchone()
            assert int(row[0]) == 1000
        finally:
            result.connection.close()
