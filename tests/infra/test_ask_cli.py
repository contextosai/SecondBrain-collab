from __future__ import annotations
import pytest

from types import SimpleNamespace

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_ask_empty_vault_guides_capture_or_ingest(test_env, monkeypatch):
    _ = test_env

    class _FakePackService:
        def __init__(self, *args, **kwargs):
            pass

        def build(self, question: str, top_k: int, persist: bool = False):
            return SimpleNamespace(relevant_facts=[], open_loops=[], prior_decisions=[])

    monkeypatch.setattr("brain.cli.ask.ContextPackService", _FakePackService)
    monkeypatch.setattr("brain.cli.ask.get_retriever", lambda: object())

    result = runner.invoke(app, ["ask", "Where did we leave this?", "--no-synthesize"])

    assert result.exit_code == 0
    assert "No relevant content found in vault." in result.stdout
    assert "sb capture" in result.stdout
    assert "sb ingest vault/" in result.stdout
    assert "sb context index" in result.stdout
