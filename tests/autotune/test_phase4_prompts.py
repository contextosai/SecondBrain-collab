"""Phase 4 tests — Prompt Management.

Covers:
1.  PromptDefinition has tags field (default empty tuple)
2.  DEFAULT_PROMPTS all carry the 'production' tag
3.  PromptTemplate has tags field (default empty frozenset)
4.  PromptStore.resolve() passes tags from PromptDefinition to PromptTemplate
5.  PromptStore.resolve_by_tag() returns template when tag matches
6.  PromptStore.resolve_by_tag() raises LookupError when tag is absent
7.  PromptStore.resolve_by_tag() raises KeyError for unknown prompt_id
8.  PromptStore.list_prompts() returns one row per known prompt
9.  list_prompts() rows include tags field
10. YAML override with tags= parsed into PromptTemplate.tags
11. YAML override without tags= gets empty frozenset
12. Markdown override with frontmatter tags= parsed into PromptTemplate.tags
13. Bundle file (prompts.yaml) with tagged entries loaded correctly
14. prompt_cmds module imports cleanly and exposes register()
15. prompts_app registered in CLI app
16. AgentHarness accepts prompt_tags kwarg without error
"""

from __future__ import annotations

import json
import textwrap

import pytest
from typer.testing import CliRunner

pytestmark = [pytest.mark.integration]

runner = CliRunner()

# ---------------------------------------------------------------------------
# 1. PromptDefinition tags field
# ---------------------------------------------------------------------------


def test_prompt_definition_has_tags_field():
    from brain.prompts.defaults import PromptDefinition

    pd = PromptDefinition(prompt_id="x", version="1.0", text="hello")
    assert pd.tags == ()


def test_prompt_definition_accepts_tags():
    from brain.prompts.defaults import PromptDefinition

    pd = PromptDefinition(
        prompt_id="x", version="1.0", text="hello", tags=("production", "staging")
    )
    assert "production" in pd.tags
    assert "staging" in pd.tags


# ---------------------------------------------------------------------------
# 2. DEFAULT_PROMPTS carry 'production' tag
# ---------------------------------------------------------------------------


def test_all_default_prompts_have_production_tag():
    from brain.prompts.defaults import DEFAULT_PROMPTS

    for prompt_id, defn in DEFAULT_PROMPTS.items():
        assert "production" in defn.tags, (
            f"DEFAULT_PROMPTS[{prompt_id!r}] is missing the 'production' tag"
        )


# ---------------------------------------------------------------------------
# 3. PromptTemplate tags field
# ---------------------------------------------------------------------------


def test_prompt_template_has_tags_field():
    from brain.prompts.store import PromptTemplate

    pt = PromptTemplate(prompt_id="x", version="1.0", text="t", source="default")
    assert pt.tags == frozenset()


def test_prompt_template_accepts_tags():
    from brain.prompts.store import PromptTemplate

    pt = PromptTemplate(
        prompt_id="x", version="1.0", text="t", source="default", tags=frozenset(["production"])
    )
    assert "production" in pt.tags


# ---------------------------------------------------------------------------
# 4. resolve() passes through tags
# ---------------------------------------------------------------------------


def test_resolve_returns_tags_from_default():
    from brain.prompts.store import PromptStore

    store = PromptStore(allow_overrides=False)
    template = store.resolve("agent.profile.default")
    assert "production" in template.tags


def test_resolve_coder_returns_tags():
    from brain.prompts.store import PromptStore

    store = PromptStore(allow_overrides=False)
    template = store.resolve("agent.profile.coder")
    assert "production" in template.tags


# ---------------------------------------------------------------------------
# 5-7. resolve_by_tag
# ---------------------------------------------------------------------------


def test_resolve_by_tag_success():
    from brain.prompts.store import PromptStore

    store = PromptStore(allow_overrides=False)
    template = store.resolve_by_tag("agent.profile.default", "production")
    assert template.prompt_id == "agent.profile.default"


def test_resolve_by_tag_raises_lookup_error_when_tag_absent():
    import pytest

    from brain.prompts.store import PromptStore

    store = PromptStore(allow_overrides=False)
    with pytest.raises(LookupError, match="does not carry tag"):
        store.resolve_by_tag("agent.profile.default", "nonexistent-tag")


def test_resolve_by_tag_raises_key_error_for_unknown_prompt():
    import pytest

    from brain.prompts.store import PromptStore

    store = PromptStore(allow_overrides=False)
    with pytest.raises(KeyError):
        store.resolve_by_tag("prompt.does.not.exist", "production")


# ---------------------------------------------------------------------------
# 8-9. list_prompts
# ---------------------------------------------------------------------------


def test_list_prompts_returns_one_row_per_prompt():
    from brain.prompts.defaults import DEFAULT_PROMPTS
    from brain.prompts.store import PromptStore

    store = PromptStore(allow_overrides=False)
    rows = store.list_prompts()
    assert len(rows) == len(DEFAULT_PROMPTS)


def test_list_prompts_rows_have_tags_field():
    from brain.prompts.store import PromptStore

    store = PromptStore(allow_overrides=False)
    for row in store.list_prompts():
        assert "tags" in row
        assert isinstance(row["tags"], list)


def test_list_prompts_default_prompts_all_have_production_tag():
    from brain.prompts.store import PromptStore

    store = PromptStore(allow_overrides=False)
    for row in store.list_prompts():
        assert "production" in row["tags"], (
            f"list_prompts row for {row['prompt_id']!r} is missing 'production' tag"
        )


# ---------------------------------------------------------------------------
# 10-11. YAML override tags parsing
# ---------------------------------------------------------------------------


def test_yaml_override_with_tags(tmp_path):
    from brain.prompts.store import PromptStore

    (tmp_path / "prompts.yaml").write_text(
        textwrap.dedent("""\
        prompts:
          agent.profile.coder:
            version: "1.1.0"
            tags: [experimental, staging]
            text: "Experimental coder prompt."
        """),
        encoding="utf-8",
    )
    store = PromptStore(overrides_dir=tmp_path)
    template = store.resolve("agent.profile.coder")
    assert "experimental" in template.tags
    assert "staging" in template.tags
    assert template.version == "1.1.0"


def test_yaml_override_without_tags_gets_empty_frozenset(tmp_path):
    from brain.prompts.store import PromptStore

    (tmp_path / "prompts.yaml").write_text(
        textwrap.dedent("""\
        prompts:
          agent.profile.coder:
            version: "1.1.0"
            text: "No tags here."
        """),
        encoding="utf-8",
    )
    store = PromptStore(overrides_dir=tmp_path)
    template = store.resolve("agent.profile.coder")
    assert template.tags == frozenset()


# ---------------------------------------------------------------------------
# 12. Markdown override tags parsing
# ---------------------------------------------------------------------------


def test_markdown_override_with_frontmatter_tags(tmp_path):
    from brain.prompts.store import PromptStore

    md_content = textwrap.dedent("""\
    ---
    version: "2.0.0"
    tags:
      - staging
      - experimental
    ---
    This is the prompt body for the default agent.
    """)
    (tmp_path / "agent.profile.default.md").write_text(md_content, encoding="utf-8")
    store = PromptStore(overrides_dir=tmp_path)
    template = store.resolve("agent.profile.default")
    assert "staging" in template.tags
    assert "experimental" in template.tags
    assert template.version == "2.0.0"


# ---------------------------------------------------------------------------
# 13. Bundle file with tagged entries
# ---------------------------------------------------------------------------


def test_bundle_file_tagged_entries_load_correctly(tmp_path):
    from brain.prompts.store import PromptStore

    bundle = textwrap.dedent("""\
    prompts:
      agent.profile.researcher:
        version: "1.2.0"
        tags: [production]
        text: "Enhanced researcher prompt for production."
      agent.profile.pm:
        version: "1.1.0"
        tags: [experimental]
        text: "Experimental PM prompt."
    """)
    (tmp_path / "prompts.yaml").write_text(bundle, encoding="utf-8")
    store = PromptStore(overrides_dir=tmp_path)

    researcher = store.resolve("agent.profile.researcher")
    assert "production" in researcher.tags
    assert researcher.version == "1.2.0"

    pm = store.resolve("agent.profile.pm")
    assert "experimental" in pm.tags
    assert pm.version == "1.1.0"


# ---------------------------------------------------------------------------
# 14. prompt_cmds module imports and exposes register()
# ---------------------------------------------------------------------------


def test_prompt_cmds_imports():
    import importlib

    mod = importlib.import_module("brain.cli.prompt_cmds")
    assert callable(getattr(mod, "register", None))


def test_prompts_replay_renders_messages_prompt_with_vars(monkeypatch, tmp_path):
    import typer

    from brain.cli.prompt_cmds import register
    from brain.config import Settings
    from brain.providers.base import ProviderResult

    app = typer.Typer()
    register(app)

    settings = Settings()
    settings.paths.prompts_dir = tmp_path / "_prompts"

    class Provider:
        def __init__(self) -> None:
            self.calls = []

        def generate(self, messages, tools):
            self.calls.append({"messages": messages, "tools": tools})
            return ProviderResult(text="ok")

    provider = Provider()
    monkeypatch.setattr("brain.config.get_settings", lambda: settings)
    monkeypatch.setattr("brain.providers.make_provider", lambda *args, **kwargs: provider)
    monkeypatch.setattr("brain.cli._factory.get_event_log", lambda: None)

    result = runner.invoke(
        app,
        [
            "replay",
            "today.brief",
            "--vars",
            json.dumps({"context_json": json.dumps({"focus": "ship tests"})}),
        ],
    )

    assert result.exit_code == 0
    assert "ok" in result.stdout
    assert len(provider.calls) == 1
    messages = provider.calls[0]["messages"]
    assert messages[0]["role"] == "system"
    assert "What Matters Today" in messages[0]["content"]
    assert "ship tests" in messages[1]["content"]


def test_prompts_replay_appends_input_text(monkeypatch, tmp_path):
    import typer

    from brain.cli.prompt_cmds import register
    from brain.config import Settings
    from brain.providers.base import ProviderResult

    app = typer.Typer()
    register(app)

    settings = Settings()
    settings.paths.prompts_dir = tmp_path / "_prompts"

    class Provider:
        def __init__(self) -> None:
            self.calls = []

        def generate(self, messages, tools):
            self.calls.append({"messages": messages, "tools": tools})
            return ProviderResult(text="done")

    provider = Provider()
    monkeypatch.setattr("brain.config.get_settings", lambda: settings)
    monkeypatch.setattr("brain.providers.make_provider", lambda *args, **kwargs: provider)
    monkeypatch.setattr("brain.cli._factory.get_event_log", lambda: None)

    result = runner.invoke(
        app,
        [
            "replay",
            "agent.profile.default",
            "--input",
            "How should I answer?",
        ],
    )

    assert result.exit_code == 0
    assert len(provider.calls) == 1
    messages = provider.calls[0]["messages"]
    assert messages[-1] == {"role": "user", "content": "How should I answer?"}


def test_prompts_replay_rejects_invalid_vars_json(monkeypatch, tmp_path):
    import typer

    from brain.cli.prompt_cmds import register
    from brain.config import Settings

    app = typer.Typer()
    register(app)

    settings = Settings()
    settings.paths.prompts_dir = tmp_path / "_prompts"

    monkeypatch.setattr("brain.config.get_settings", lambda: settings)

    result = runner.invoke(
        app,
        ["replay", "today.brief", "--vars", "{bad-json}"],
    )

    assert result.exit_code == 1
    assert "Invalid --vars JSON" in result.stdout


# ---------------------------------------------------------------------------
# 15. prompts_app registered in CLI
# ---------------------------------------------------------------------------


def test_cli_prompts_app_registered():
    from brain.cli import app

    group_names = {g.name for g in app.registered_groups}
    assert "prompts" in group_names


# ---------------------------------------------------------------------------
# 16. AgentHarness accepts prompt_tags
# ---------------------------------------------------------------------------


def test_agent_harness_accepts_prompt_tags():
    """AgentHarness should not raise when prompt_tags is supplied."""
    from unittest.mock import MagicMock

    from brain.agent.harness import AgentHarness

    provider = MagicMock()
    tools = MagicMock()
    event_log = MagicMock()

    harness = AgentHarness(
        provider=provider,
        tools=tools,
        event_log=event_log,
        prompt_id="agent.profile.default",
        prompt_version="1.0.0",
        prompt_tags=frozenset(["production"]),
    )
    assert harness._prompt_tags == frozenset(["production"])
