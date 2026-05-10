from __future__ import annotations

import textwrap
import warnings

from brain.prompts import PromptStore


def test_store_resolves_latest_active_version_and_alias(tmp_path) -> None:
    (tmp_path / "v1.yaml").write_text(
        textwrap.dedent(
            """\
            id: test.alias
            version: "1"
            kind: text
            engine: minimal
            aliases: [test.current]
            text: "v1"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "v2.yaml").write_text(
        textwrap.dedent(
            """\
            id: test.alias
            version: "2"
            kind: text
            engine: minimal
            aliases: [test.latest]
            text: "v2"
            """
        ),
        encoding="utf-8",
    )
    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    assert store.resolve("test.alias").version == "2"
    assert store.resolve("test.latest").text == "v2"
    assert store.get("test.alias", version="1").text == "v1"


def test_deprecated_prompts_warn(tmp_path) -> None:
    (tmp_path / "deprecated.yaml").write_text(
        textwrap.dedent(
            """\
            id: test.deprecated
            version: "1"
            kind: text
            engine: minimal
            status: deprecated
            deprecation_message: "Use test.new instead."
            text: "old"
            """
        ),
        encoding="utf-8",
    )
    store = PromptStore(specs_dir=tmp_path, allow_overrides=False)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        template = store.resolve("test.deprecated")
    assert template.text == "old"
    assert any("Use test.new instead." in str(item.message) for item in caught)
