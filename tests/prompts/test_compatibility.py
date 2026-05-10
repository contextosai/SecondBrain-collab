from __future__ import annotations

import warnings
import textwrap

from brain.prompts import PromptStore
from brain.prompts.compatibility import legacy_prompt_template


def test_legacy_prompt_template_warns_and_returns_template() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        template = legacy_prompt_template(
            "Legacy prompt body",
            source="brain/example.py",
            suggested_prompt_id="example.prompt",
        )
    assert template.prompt_id == "example.prompt"
    assert template.status == "deprecated"
    assert any("Migrate to example.prompt" in str(item.message) for item in caught)


def test_find_legacy_flags_inline_prompt_patterns(tmp_path) -> None:
    bad_file = tmp_path / "bad_prompt.py"
    bad_file.write_text(
        textwrap.dedent(
            '''\
            def run(provider):
                return provider.generate(
                    messages=[{"role": "system", "content": """A long inline system prompt."""}],
                    tools=[],
                )
            '''
        ),
        encoding="utf-8",
    )
    findings = PromptStore(allow_overrides=False).find_legacy(root=tmp_path)
    assert findings
    assert findings[0]["path"].endswith("bad_prompt.py")
