"""Parity guardrails for the SwiftUI command palette layer."""

from __future__ import annotations

from pathlib import Path

from brain.ui_schema import load_cli_schema


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
APP_SOURCE = (
    REPO_ROOT
    / "mac"
    / "SecondBrainMac"
    / "SecondBrainMac"
    / "Core"
    / "Networking"
    / "SBClient.swift"
)
PALETTE_SOURCE = (
    REPO_ROOT
    / "mac"
    / "SecondBrainMac"
    / "SecondBrainMac"
    / "Core"
    / "CommandPalette"
    / "CommandPalette.swift"
)


def test_swift_command_palette_is_schema_driven() -> None:
    source = APP_SOURCE.read_text(encoding="utf-8")
    palette = PALETTE_SOURCE.read_text(encoding="utf-8")
    assert "/cli/schema" in source
    assert '.filter { $0.kind == "command" }' in source
    assert "SBPaletteFilter" in palette


def test_schema_has_commands_for_palette() -> None:
    schema = load_cli_schema()
    commands = [row for row in schema.get("commands", []) if row.get("kind") == "command"]
    assert commands
