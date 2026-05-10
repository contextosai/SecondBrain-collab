"""Shared fixtures for agent tests."""

from pathlib import Path

import pytest

from brain.state import EventLog


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Create a fresh test database with migrations applied."""
    db = tmp_path / "test.db"
    EventLog(db_path=db)
    return db
