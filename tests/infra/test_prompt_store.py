"""Tests for prompt store defaults and overrides."""

from __future__ import annotations

import logging

from brain.prompts import PromptStore


def test_prompt_store_resolves_defaults_without_overrides(tmp_path) -> None:
    store = PromptStore(overrides_dir=tmp_path / "missing")
    template = store.resolve("meeting.adk.extractor.instruction")
    assert template.prompt_id == "meeting.adk.extractor.instruction"
    assert template.version == "1.0.0"
    assert template.source == "default"
    assert "Extract structured meeting outputs" in template.text


def test_prompt_store_bundle_override_takes_precedence(tmp_path) -> None:
    overrides_dir = tmp_path / "_prompts"
    overrides_dir.mkdir(parents=True, exist_ok=True)
    (overrides_dir / "prompts.yaml").write_text(
        """
prompts:
  meeting.adk.extractor.instruction:
    version: "1.1.0"
    text: "Custom extractor prompt for tests."
""".strip(),
        encoding="utf-8",
    )

    store = PromptStore(overrides_dir=overrides_dir)
    template = store.resolve("meeting.adk.extractor.instruction")
    assert template.version == "1.1.0"
    assert template.text == "Custom extractor prompt for tests."
    assert "override:" in template.source


def test_prompt_store_markdown_override_with_frontmatter(tmp_path) -> None:
    overrides_dir = tmp_path / "_prompts"
    nested = overrides_dir / "meeting" / "adk" / "notifier"
    nested.mkdir(parents=True, exist_ok=True)
    (nested / "instruction.md").write_text(
        """
---
version: "2.0.0"
---
Group by owner and include escalation channel.
""".strip(),
        encoding="utf-8",
    )

    store = PromptStore(overrides_dir=overrides_dir)
    template = store.resolve("meeting.adk.notifier.instruction")
    assert template.version == "2.0.0"
    assert template.text == "Group by owner and include escalation channel."
    assert "override:" in template.source


def test_prompt_store_ignores_empty_bundle_and_readme_without_warning(tmp_path, caplog) -> None:
    overrides_dir = tmp_path / "_prompts"
    overrides_dir.mkdir(parents=True, exist_ok=True)
    (overrides_dir / "README.md").write_text("# Prompt Overrides\n", encoding="utf-8")
    (overrides_dir / "prompts.yaml").write_text("prompts: {}\n", encoding="utf-8")

    caplog.set_level(logging.WARNING, logger="brain.prompts.loader")
    caplog.set_level(logging.WARNING, logger="brain.prompts.store")

    store = PromptStore(overrides_dir=overrides_dir)
    template = store.resolve("meeting.adk.extractor.instruction")

    assert template.prompt_id == "meeting.adk.extractor.instruction"
    assert not caplog.records
