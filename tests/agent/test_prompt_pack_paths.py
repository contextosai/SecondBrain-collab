from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from brain.agent_builder.models import PromptPackManifest
from brain.agent_builder.prompt_pack import build_pack_checksums, load_prompt_pack
from brain.capabilities import PathResolutionError
from brain.config import get_repo_root


def _pack(**paths: str | None) -> PromptPackManifest:
    return PromptPackManifest(
        pack_id="prompts.demo",
        agent_id="agent-demo",
        **paths,
    )


def test_prompt_pack_loader_supports_relative_and_file_refs(tmp_path: Path) -> None:
    agents_dir = tmp_path / "state" / "agents"
    prompt_dir = agents_dir / "agent-demo" / "prompts"
    prompt_dir.mkdir(parents=True)
    (prompt_dir / "system.md").write_text("relative system\n", encoding="utf-8")
    (prompt_dir / "instructions.md").write_text("file instructions\n", encoding="utf-8")

    pack = load_prompt_pack(
        _pack(
            system_path="prompts/system.md",
            instructions_path="file://prompts/instructions.md",
        ),
        agents_dir,
    )

    assert pack.system == "relative system\n"
    assert pack.instructions == "file instructions\n"


def test_prompt_pack_loader_supports_repo_and_state_refs(tmp_path: Path) -> None:
    agents_dir = tmp_path / "state" / "agents"
    state_prompt = tmp_path / "state" / "shared" / "tool-guides.md"
    state_prompt.parent.mkdir(parents=True)
    state_prompt.write_text("state guide\n", encoding="utf-8")

    pack = load_prompt_pack(
        _pack(
            system_path="repo://README.md",
            tool_guides_path="state://shared/tool-guides.md",
        ),
        agents_dir,
        state_dir=tmp_path / "state",
    )

    assert pack.system == (get_repo_root() / "README.md").read_text(encoding="utf-8")
    assert pack.tool_guides == "state guide\n"


def test_prompt_pack_loader_blocks_path_escape(tmp_path: Path) -> None:
    agents_dir = tmp_path / "state" / "agents"
    outside = agents_dir / "system.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("outside\n", encoding="utf-8")

    with pytest.raises(PathResolutionError):
        load_prompt_pack(_pack(system_path="../system.md"), agents_dir)


def test_prompt_pack_checksums_use_shared_path_resolver(tmp_path: Path) -> None:
    agents_dir = tmp_path / "state" / "agents"
    prompt = agents_dir / "agent-demo" / "prompts" / "system.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("checksum\n", encoding="utf-8")

    checksums = build_pack_checksums(
        _pack(system_path="file://prompts/system.md"),
        agents_dir,
    )

    assert checksums == {"system": hashlib.sha256(b"checksum\n").hexdigest()}
