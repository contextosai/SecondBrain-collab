from __future__ import annotations

import textwrap

from brain.prompts import PromptStore


def test_jinja_backend_is_opt_in(tmp_path) -> None:
    (tmp_path / "minimal.v1.yaml").write_text(
        textwrap.dedent(
            """\
            id: test.minimal
            version: "1"
            kind: text
            engine: minimal
            variables:
              - name: enabled
                type: bool
            text: "{% if enabled %}yes{% else %}no{% endif %}"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "jinja.v1.yaml").write_text(
        textwrap.dedent(
            """\
            id: test.jinja
            version: "1"
            kind: text
            engine: jinja2
            variables:
              - name: enabled
                type: bool
            text: "{% if enabled %}yes{% else %}no{% endif %}"
            """
        ),
        encoding="utf-8",
    )
    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    assert (
        store.render("test.minimal", variables={"enabled": True}).rendered_text
        == "{% if enabled %}yes{% else %}no{% endif %}"
    )
    assert store.render("test.jinja", variables={"enabled": True}).rendered_text == "yes"
