from __future__ import annotations

import textwrap

import pytest

from brain.prompts import PromptStore


def test_wrong_variable_type_fails_clearly(tmp_path) -> None:
    (tmp_path / "typed.yaml").write_text(
        textwrap.dedent(
            """\
            id: test.bool
            version: "1"
            kind: text
            engine: minimal
            variables:
              - name: enabled
                type: bool
            text: "{{enabled}}"
            """
        ),
        encoding="utf-8",
    )
    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    with pytest.raises(ValueError, match="Cannot coerce"):
        store.render("test.bool", variables={"enabled": "maybe"})


def test_validation_reports_no_issues_for_bundled_prompts() -> None:
    store = PromptStore(allow_overrides=False)
    assert store.validate() == []


def test_judges_load_from_yaml(tmp_path) -> None:
    (tmp_path / "judge.yaml").write_text(
        textwrap.dedent(
            """\
            id: evaluator.example
            version: "1"
            kind: grader
            engine: minimal
            text: "grade {{response_text}}"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "app.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.prompt
            version: "1"
            kind: text
            engine: minimal
            metadata:
              judge_policy: none
            judges:
              - prompt: evaluator.example
                when_inputs_present: [request_text, response_text]
            text: "answer {{question}}"
            """
        ),
        encoding="utf-8",
    )

    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    template = store.get("app.prompt")

    assert len(template.judges) == 1
    assert template.judges[0].prompt == "evaluator.example"
    assert list(template.judges[0].when_inputs_present) == ["request_text", "response_text"]


def test_validation_reports_invalid_judge_reference(tmp_path) -> None:
    (tmp_path / "app.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.prompt
            version: "1"
            kind: text
            engine: minimal
            metadata:
              judge_policy: none
            judges:
              - prompt: evaluator.missing
                when_inputs_present: [request_text, response_text]
            text: "answer"
            """
        ),
        encoding="utf-8",
    )

    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    issues = store.validate()

    assert any("evaluator.missing" in issue for issue in issues)


def test_validation_reports_undeclared_prompt_variable(tmp_path) -> None:
    (tmp_path / "app.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.prompt
            version: "1"
            kind: text
            engine: minimal
            text: "hello {{name}}"
            """
        ),
        encoding="utf-8",
    )

    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    issues = store.validate()

    assert any("undeclared variable" in issue and "name" in issue for issue in issues)


def test_validation_reports_unused_prompt_variable(tmp_path) -> None:
    (tmp_path / "app.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.prompt
            version: "1"
            kind: text
            engine: minimal
            variables:
              - name: unused
                type: str
                required: false
            text: "hello"
            """
        ),
        encoding="utf-8",
    )

    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    issues = store.validate()

    assert any("unused variable" in issue and "unused" in issue for issue in issues)


def test_validation_understands_jinja2_control_variables(tmp_path) -> None:
    (tmp_path / "app.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.prompt
            version: "1"
            kind: text
            engine: jinja2
            variables:
              - name: items
                type: json
                required: true
            text: |
              {% for item in items %}
              - {{ item.name }}
              {% endfor %}
            """
        ),
        encoding="utf-8",
    )

    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)

    assert store.validate() == []


def test_validation_reports_non_grader_judge_reference(tmp_path) -> None:
    (tmp_path / "judge.yaml").write_text(
        textwrap.dedent(
            """\
            id: evaluator.not_grader
            version: "1"
            kind: text
            engine: minimal
            text: "not a grader"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "app.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.prompt
            version: "1"
            kind: text
            engine: minimal
            metadata:
              judge_policy: none
            judges:
              - prompt: evaluator.not_grader
                when_inputs_present: [request_text, response_text]
            text: "answer"
            """
        ),
        encoding="utf-8",
    )

    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    issues = store.validate()

    assert any("kind=grader" in issue for issue in issues)


def test_missing_when_inputs_present_fails(tmp_path) -> None:
    (tmp_path / "judge.yaml").write_text(
        textwrap.dedent(
            """\
            id: evaluator.example
            version: "1"
            kind: grader
            engine: minimal
            text: "grade {{response_text}}"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "app.yaml").write_text(
        textwrap.dedent(
            """\
            id: app.prompt
            version: "1"
            kind: text
            engine: minimal
            metadata:
              judge_policy: none
            judges:
              - prompt: evaluator.example
            text: "answer"
            """
        ),
        encoding="utf-8",
    )

    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)

    with pytest.raises(KeyError):
        store.get("app.prompt")


def test_bundled_non_grader_prompts_get_baseline_judge_bundle() -> None:
    store = PromptStore(allow_overrides=False)

    template = store.get("agent.profile.default")

    assert [judge.prompt for judge in template.judges] == [
        "evaluator.response_relevance",
        "evaluator.response_faithfulness",
        "evaluator.response_completeness",
        "evaluator.response_clarity",
    ]
