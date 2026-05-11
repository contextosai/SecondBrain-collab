"""CLI tests for `sb traces events` event-log inspection."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_traces_events_lists_trace_aware_runtime_events(test_env) -> None:
    _ = test_env
    settings = get_settings()
    event_log = EventLog(settings.paths.db_path)
    event_log.log_event(
        event_type="runtime.test.trace",
        actor="agent",
        session_id="sess_trace_cli_1",
        status="completed",
        trace_id="trace_evt_cli_1",
        metadata={"source": "tests"},
    )

    result = runner.invoke(
        app,
        [
            "traces",
            "events",
            "--event-type",
            "runtime.test.trace",
            "--trace-id",
            "trace_evt_cli_1",
            "--json",
        ],
    )
    assert result.exit_code == 0
    assert "runtime.test.trace" in result.stdout
    assert "trace_evt_cli_1" in result.stdout
