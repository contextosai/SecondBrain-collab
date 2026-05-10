from __future__ import annotations

import importlib
from importlib import resources
import zipfile

from brain.prompts import DEFAULT_PROMPTS, PromptStore


def test_bundled_defaults_load_from_specs() -> None:
    assert "agent.profile.default" in DEFAULT_PROMPTS
    assert DEFAULT_PROMPTS["agent.profile.default"].text.startswith("You are SecondBrain")


def test_store_can_resolve_migrated_prompt() -> None:
    store = PromptStore(allow_overrides=False)
    template = store.resolve("planner.llm.system")
    assert template.prompt_id == "planner.llm.system"
    assert template.engine == "minimal"
    assert "task decomposition agent" in template.text


def test_store_can_resolve_specialist_agent_profile_prompts() -> None:
    store = PromptStore(allow_overrides=False)

    for prompt_id in (
        "agent.profile.memory-curator",
        "agent.profile.repo-scanner",
        "agent.profile.security-reviewer",
    ):
        template = store.resolve(prompt_id)
        assert template.prompt_id == prompt_id
        assert template.engine == "minimal"
        assert "production" in template.tags


def test_store_can_load_specs_from_zip_resources(tmp_path, monkeypatch) -> None:
    archive = tmp_path / "prompt_pkg.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("zip_prompts/__init__.py", "")
        zf.writestr(
            "zip_prompts/specs/example/example.prompt.v1.yaml",
            "\n".join(
                [
                    "id: zip.example",
                    "version: v1",
                    "kind: text",
                    "engine: minimal",
                    "status: active",
                    "text: Hello from a zipped prompt.",
                ]
            ),
        )

    monkeypatch.syspath_prepend(str(archive))
    importlib.invalidate_caches()

    specs_dir = resources.files("zip_prompts") / "specs"
    store = PromptStore(specs_dir=specs_dir, allow_overrides=False)

    template = store.resolve("zip.example")
    assert template.text == "Hello from a zipped prompt."
