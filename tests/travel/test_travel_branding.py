"""Branding guardrails for travel-agent surfaces."""

from __future__ import annotations

from pathlib import Path


def _legacy_brand_token() -> str:
    return "".join(["my", "ra"])


def test_travel_surfaces_do_not_reference_legacy_brand():
    roots = [
        Path("brain/travel"),
    ]
    single_files = [
        Path("brain/agent/tools_travel.py"),
        Path("brain/cli/travel.py"),
        Path("brain/chat/commands/travel.py"),
        Path("docs/agentic-ai-user-guide.md"),
    ]

    checked = 0
    forbidden = _legacy_brand_token()
    for root in roots:
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert forbidden not in text.lower(), f"Found disallowed branding in {path}"
            checked += 1

    for path in single_files:
        if not path.exists():
            continue  # file was removed; no legacy branding to check
        text = path.read_text(encoding="utf-8")
        assert forbidden not in text.lower(), f"Found disallowed branding in {path}"
        checked += 1

    assert checked > 0
