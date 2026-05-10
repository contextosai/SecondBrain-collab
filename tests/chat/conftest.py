from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _openai_key_for_chat_tests(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
