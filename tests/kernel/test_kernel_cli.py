"""Tests for brain.cli.kernel_cmd and brain.cli.meeting_cmd."""

from __future__ import annotations

import json
import re

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences from Rich-rendered output."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


@pytest.fixture(autouse=True)
def _force_wide_rich(monkeypatch):
    """Force Typer's Rich console to render at a wide terminal.

    Linux CI runners detect a narrow stdout (~60-80 cols) when the
    CliRunner captures into a pipe. Rich then truncates table cells
    and wraps option names, so substring assertions like
    ``"meeting.extract_actions" in result.output`` fail even though
    the tool IS registered and rendered. Patching
    ``typer.rich_utils.MAX_WIDTH`` is the cross-version way to force
    a known width — ``Console(..., width=MAX_WIDTH)`` reads it at
    construction time, before any terminal-size detection runs.
    """
    import typer.rich_utils as _rich_utils

    monkeypatch.setattr(_rich_utils, "MAX_WIDTH", 1000)
    monkeypatch.setenv("COLUMNS", "1000")


# ---------------------------------------------------------------------------
# sb kernel info
# ---------------------------------------------------------------------------


def test_kernel_info():
    result = runner.invoke(app, ["kernel", "info"])
    assert result.exit_code == 0
    assert "SecondBrain Kernel" in result.output
    assert "brain.kernel.run_context" in result.output
    assert "SafetyMode" in result.output
    assert "memory_tiers" not in result.output  # rich text, not JSON keys


def test_kernel_info_json():
    result = runner.invoke(app, ["kernel", "info", "--json"])
    assert result.exit_code == 0
    data = json.loads(_strip_ansi(result.output))
    assert "packages" in data
    assert "safety_modes" in data
    assert "memory_tiers" in data
    assert "normal" in data["safety_modes"]


# ---------------------------------------------------------------------------
# sb kernel namespaces
# ---------------------------------------------------------------------------


def test_kernel_namespaces():
    result = runner.invoke(app, ["kernel", "namespaces"])
    assert result.exit_code == 0
    assert "kernel" in result.output
    assert "meeting" in result.output
    assert "kernel.tool.dispatch" in result.output


def test_kernel_namespaces_json():
    result = runner.invoke(app, ["kernel", "namespaces", "--json"])
    assert result.exit_code == 0
    data = json.loads(_strip_ansi(result.output))
    assert "kernel" in data
    assert "meeting" in data
    assert "mkt" in data
    assert "platform" in data


# ---------------------------------------------------------------------------
# sb kernel tools
# ---------------------------------------------------------------------------


def test_kernel_tools():
    result = runner.invoke(app, ["kernel", "tools"])
    assert result.exit_code == 0
    assert "meeting.extract_actions" in result.output
    assert "meeting.summarize" in result.output


def test_kernel_tools_json():
    result = runner.invoke(app, ["kernel", "tools", "--json"])
    assert result.exit_code == 0
    data = json.loads(_strip_ansi(result.output))
    assert isinstance(data, list)
    ids = [t["tool_id"] for t in data]
    assert "meeting.extract_actions" in ids
    assert "meeting.detect_owners" in ids
    assert all(t["contract_fingerprint"].startswith("sha256:") for t in data)


def test_kernel_tools_safety_filter():
    result = runner.invoke(app, ["kernel", "tools", "--safety", "read_only"])
    assert result.exit_code == 0
    # All meeting tools are read_only so all should be listed
    assert "meeting.extract_actions" in result.output


def test_kernel_tools_invalid_safety():
    result = runner.invoke(app, ["kernel", "tools", "--safety", "unknown_class"])
    assert result.exit_code != 0


def test_kernel_tools_agent_filter(monkeypatch):
    from brain.kernel.contracts import SafetyClass, ToolSpec

    specs = [
        ToolSpec(tool_id="tool.open", name="Open", safety_class=SafetyClass.READ_ONLY),
        ToolSpec(
            tool_id="tool.admin",
            name="Admin",
            safety_class=SafetyClass.READ_ONLY,
            allowlisted_agents=["admin-agent"],
        ),
        ToolSpec(
            tool_id="tool.wildcard",
            name="Wildcard",
            safety_class=SafetyClass.READ_ONLY,
            allowlisted_agents=["*"],
        ),
    ]
    monkeypatch.setattr("brain.meeting.tools.TOOL_SPECS", specs)

    result = runner.invoke(app, ["kernel", "tools", "--agent", "normal-agent", "--json"])

    assert result.exit_code == 0
    data = json.loads(_strip_ansi(result.output))
    ids = [row["tool_id"] for row in data]
    assert ids == ["tool.open", "tool.wildcard"]


# ---------------------------------------------------------------------------
# sb meeting extract
# ---------------------------------------------------------------------------


def test_meeting_extract_text():
    result = runner.invoke(
        app,
        ["meeting", "extract", "--text", "Alice: I will fix the bug by Friday."],
    )
    assert result.exit_code == 0
    assert "Trace" in result.output
    assert "Action Items" in result.output


def test_meeting_extract_text_with_title():
    result = runner.invoke(
        app,
        ["meeting", "extract", "--text", "Bob: Will deploy by Monday.", "--title", "Sprint Sync"],
    )
    assert result.exit_code == 0
    assert "Sprint Sync" in result.output


def test_meeting_extract_json_out():
    result = runner.invoke(
        app,
        ["meeting", "extract", "--text", "Alice: I'll handle this.", "--json"],
    )
    assert result.exit_code == 0
    data = json.loads(_strip_ansi(result.output))
    assert "action_items" in data
    assert "risks" in data
    assert "trace_id" in data
    assert data["trace_id"] != ""


def test_meeting_extract_no_input():
    result = runner.invoke(app, ["meeting", "extract"])
    # Should fail with a message asking for input
    assert result.exit_code != 0


def test_meeting_extract_missing_file():
    result = runner.invoke(app, ["meeting", "extract", "/nonexistent/path.txt"])
    assert result.exit_code != 0
    assert "not found" in result.output.lower() or "Error" in result.output
