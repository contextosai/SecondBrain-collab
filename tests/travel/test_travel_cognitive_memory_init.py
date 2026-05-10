"""Regression tests for travel cognitive memory initialization."""

from __future__ import annotations

import logging

import pytest

from brain.config import get_settings
from brain.travel.cognitive import CognitiveTravelCoordinator


@pytest.mark.skipif(not get_settings().memory.enabled, reason="memory disabled in settings")
def test_cognitive_memory_policy_initializes_with_settings(tmp_path, caplog) -> None:
    caplog.set_level(logging.WARNING)
    coordinator = CognitiveTravelCoordinator(db_path=tmp_path / "events.db")
    assert coordinator._memory_retriever is not None
    assert coordinator._memory_extractor is not None
    assert "MemoryPolicy.__init__() missing" not in caplog.text
