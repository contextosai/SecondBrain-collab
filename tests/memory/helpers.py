from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.memory import MemoryPolicy, MemoryStore
from brain.state import EventLog, run_migrations


runner = CliRunner()


def initialized_settings():
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return settings


def event_log(settings=None) -> EventLog:
    settings = settings or initialized_settings()
    return EventLog(settings.paths.db_path)


def database_path(database: StateDatabase = StateDatabase.MEMORY) -> Path:
    settings = initialized_settings()
    return db_path_for(database, settings.paths.db_path)


def memory_store(*, settings=None, semantic_index=None) -> MemoryStore:
    settings = settings or initialized_settings()
    return MemoryStore(
        settings.paths.db_path,
        event_log=event_log(settings),
        semantic_index=semantic_index,
    )


def memory_policy(settings=None) -> MemoryPolicy:
    settings = settings or initialized_settings()
    return MemoryPolicy(settings.memory)
