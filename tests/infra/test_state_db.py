from __future__ import annotations

import sqlite3
import threading

from brain.state import db as state_db
from brain.state.db import get_connection, get_write_queue, reset_write_queue


def test_get_connection_creates_parent_directories(tmp_path):
    db_path = tmp_path / "missing" / "nested" / "runtime.db"

    with get_connection(db_path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS test_rows (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO test_rows(value) VALUES ('ok')")

    assert db_path.exists()
    assert db_path.parent.exists()


def test_write_queue_can_open_database_in_missing_parent_directory(tmp_path):
    db_path = tmp_path / "missing" / "queued" / "runtime.db"
    queue = get_write_queue(db_path)

    try:
        queue.execute_sync(
            "CREATE TABLE IF NOT EXISTS queued_rows (id INTEGER PRIMARY KEY, value TEXT)"
        )
        queue.execute_sync("INSERT INTO queued_rows(value) VALUES (?)", ("ok",))

        with get_connection(db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM queued_rows").fetchone()[0]
        assert count == 1
    finally:
        reset_write_queue(db_path)


def test_get_write_queue_does_not_register_per_queue_atexit_callbacks(tmp_path, monkeypatch):
    db_path = tmp_path / "runtime.db"
    registered: list[object] = []

    monkeypatch.setattr(state_db.atexit, "register", lambda callback: registered.append(callback))
    queue = get_write_queue(db_path)

    try:
        queue.execute_sync("CREATE TABLE IF NOT EXISTS queued_rows (id INTEGER PRIMARY KEY)")
        assert registered == []
    finally:
        reset_write_queue(db_path)


def test_write_queue_reports_open_failure_without_thread_warning(tmp_path, monkeypatch):
    db_path = tmp_path / "missing" / "runtime.db"

    def fail_open(*args, **kwargs):  # noqa: ANN002, ANN003
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(state_db, "get_connection", fail_open)
    write_queue = state_db.WriteQueue(db_path)
    done = threading.Event()
    errors: list[Exception | None] = []

    def callback(lastrowid: int | None, error: Exception | None) -> None:
        errors.append(error)
        done.set()

    try:
        write_queue.execute("CREATE TABLE queued_rows (id INTEGER PRIMARY KEY)", callback=callback)

        assert done.wait(timeout=2.0)
        assert isinstance(errors[0], sqlite3.OperationalError)
        assert write_queue.snapshot()["open_failures"] == 1
    finally:
        write_queue.stop()
