"""CLI tests for compiled context pack output."""

from __future__ import annotations
import pytest

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_pack_compiled_outputs_runtime_envelope(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["pack", "Summarize release status", "--compiled", "--json"])
    assert result.exit_code == 0
    assert '"compiled_prompt"' in result.stdout
    assert '"manifests"' in result.stdout
    assert '"runtime_controls"' in result.stdout

    settings = get_settings()
    events = EventLog(settings.paths.db_path).get_recent_events(limit=30)
    event_types = {e["event_type"] for e in events}
    assert "context_pack.compiled" in event_types
