from __future__ import annotations

from pathlib import Path


def test_demo_vault_contains_expected_public_seed_docs() -> None:
    root = Path(__file__).resolve().parents[2] / "demo_vault"
    assert (root / "README.md").exists()
    assert (root / "00_inbox" / "orion-launch-notes.md").exists()
    assert (root / "03_decisions" / "2026-04-18-release-scope.md").exists()
    assert (root / "04_meetings" / "2026-04-19-product-sync.md").exists()


def test_custom_tool_example_exists() -> None:
    root = Path(__file__).resolve().parents[2] / "examples" / "custom_tool"
    assert (root / "README.md").exists()
    assert (root / "run.py").exists()
