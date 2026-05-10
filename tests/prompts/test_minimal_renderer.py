from __future__ import annotations

import textwrap

import pytest

from brain.prompts import PromptStore


def test_minimal_renderer_substitutes_variables() -> None:
    store = PromptStore(allow_overrides=False)
    rendered = store.render(
        "planner.llm.user",
        variables={"goal": "Ship tests", "available_tool_ids_json": '["a","b"]'},
    )
    assert "Ship tests" in (rendered.rendered_text or "")
    assert '"a","b"' in (rendered.rendered_text or "")


def test_minimal_renderer_applies_defaults(tmp_path) -> None:
    spec_path = tmp_path / "defaulted.v1.yaml"
    spec_path.write_text(
        textwrap.dedent(
            """\
            id: test.defaulted
            version: "1"
            kind: text
            engine: minimal
            defaults:
              greeting: hello
            variables:
              - name: greeting
                type: str
                required: false
            text: "{{greeting}} world"
            """
        ),
        encoding="utf-8",
    )
    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    rendered = store.render("test.defaulted", variables={})
    assert rendered.rendered_text == "hello world"


def test_minimal_renderer_missing_variable_fails_cleanly() -> None:
    store = PromptStore(allow_overrides=False)
    with pytest.raises(ValueError, match="Missing required prompt variables"):
        store.render("planner.llm.user", variables={"goal": "Ship tests"})


def test_include_expansion_is_deterministic(tmp_path) -> None:
    (tmp_path / "shared.base.v1.yaml").write_text(
        textwrap.dedent(
            """\
            id: test.shared
            version: "1"
            kind: text
            engine: minimal
            text: "Shared intro"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "main.v1.yaml").write_text(
        textwrap.dedent(
            """\
            id: test.main
            version: "1"
            kind: text
            engine: minimal
            includes:
              - prompt: test.shared
            variables:
              - name: name
                type: str
            text: "Hello {{name}}"
            """
        ),
        encoding="utf-8",
    )
    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    rendered_one = store.render("test.main", variables={"name": "Ada"})
    rendered_two = store.render("test.main", variables={"name": "Ada"})
    assert rendered_one.rendered_text == "Shared intro\n\nHello Ada"
    assert rendered_one.render_hash == rendered_two.render_hash
