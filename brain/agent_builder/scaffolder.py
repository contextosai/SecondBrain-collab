"""AgentScaffolder — write agent files to disk atomically.

Files written under ``<state_dir>/agents/<agent_id>/``:
  manifest.json
  prompts/system.md
  prompts/instructions.md
  prompts/examples.md      (if provided)
  prompts/tool_guides.md   (if provided)
  eval/golden.yaml
  README.md
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .models import AgentManifest, PromptPackManifest
from .prompt_pack import build_pack_checksums
from .validation import validate_agent_registration


@dataclass
class ScaffoldResult:
    agent_dir: Path
    written_files: list[Path] = field(default_factory=list)
    skipped_files: list[Path] = field(default_factory=list)


class AgentScaffolder:
    """Write agent artefacts to disk atomically (temp file → rename)."""

    def __init__(self, agents_dir: Path) -> None:
        """
        Args:
            agents_dir: ``<state_dir>/agents/`` directory.
        """
        self.agents_dir = agents_dir

    def scaffold(
        self,
        manifest: AgentManifest,
        prompt_pack: PromptPackManifest,
        prompt_contents: dict[str, str],
        *,
        force: bool = False,
    ) -> ScaffoldResult:
        """Create the agent directory tree and write all files.

        Uses atomic temp-file-then-rename so partial writes don't corrupt state.

        Args:
            manifest: Compiled AgentManifest.
            prompt_pack: PromptPackManifest (paths are relative to agent dir).
            prompt_contents: Mapping of relative path → file text content.
            force: If True overwrite existing files; otherwise skip.

        Returns:
            ScaffoldResult with lists of written and skipped files.
        """
        validate_agent_registration(
            manifest,
            prompt_pack,
            prompt_contents=prompt_contents,
        ).raise_for_errors()
        agent_dir = self.agents_dir / manifest.id
        agent_dir.mkdir(parents=True, exist_ok=True)
        (agent_dir / "prompts").mkdir(exist_ok=True)
        (agent_dir / "eval").mkdir(exist_ok=True)

        result = ScaffoldResult(agent_dir=agent_dir)

        # 1. Write prompt files
        for rel_path, content in prompt_contents.items():
            dest = agent_dir / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() and not force:
                result.skipped_files.append(dest)
                continue
            _atomic_write(dest, content)
            result.written_files.append(dest)

        # 2. Recompute checksums after writing
        checksums = build_pack_checksums(prompt_pack, self.agents_dir)
        pack_with_checksums = prompt_pack.model_copy(update={"checksums": checksums})

        # 3. Write manifest.json
        manifest_path = agent_dir / "manifest.json"
        if not manifest_path.exists() or force:
            _atomic_write(
                manifest_path,
                json.dumps(manifest.model_dump(mode="json"), indent=2),
            )
            result.written_files.append(manifest_path)
        else:
            result.skipped_files.append(manifest_path)

        # 4. Write prompt_pack.json
        pack_path = agent_dir / "prompt_pack.json"
        if not pack_path.exists() or force:
            _atomic_write(
                pack_path,
                json.dumps(pack_with_checksums.model_dump(mode="json"), indent=2),
            )
            result.written_files.append(pack_path)
        else:
            result.skipped_files.append(pack_path)

        # 5. Write eval/golden.yaml
        golden_path = agent_dir / "eval" / "golden.yaml"
        if not golden_path.exists() or force:
            golden_data = {
                "agent_id": manifest.id,
                "agent_name": manifest.name,
                "golden_tests": [
                    {"description": t, "input": {}, "expected_keywords": []}
                    for t in manifest.eval.golden_tests
                ],
            }
            _atomic_write(golden_path, yaml.safe_dump(golden_data, allow_unicode=True))
            result.written_files.append(golden_path)
        else:
            result.skipped_files.append(golden_path)

        # 6. Write README.md
        readme_path = agent_dir / "README.md"
        if not readme_path.exists() or force:
            _atomic_write(readme_path, _make_readme(manifest))
            result.written_files.append(readme_path)
        else:
            result.skipped_files.append(readme_path)

        return result


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _atomic_write(dest: Path, content: str) -> None:
    """Write *content* to *dest* atomically (write temp → rename)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=dest.parent,
        prefix=f".{dest.name}.tmp.",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, dest)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _make_readme(manifest: AgentManifest) -> str:
    intents = ", ".join(manifest.capabilities.intents) or "(none)"
    tags = ", ".join(manifest.capabilities.tags) or "(none)"
    mcp = ", ".join(s.server_name for s in manifest.tools.mcp_servers) or "(none)"
    subagents = ", ".join(c.agent_id for c in manifest.subagents.children) or "(none)"
    return (
        f"# {manifest.name}\n\n"
        f"{manifest.description}\n\n"
        f"| Field | Value |\n"
        f"|-------|-------|\n"
        f"| ID | `{manifest.id}` |\n"
        f"| Slug | `{manifest.slug}` |\n"
        f"| Version | {manifest.version} |\n"
        f"| Author | {manifest.author or '—'} |\n"
        f"| Intents | {intents} |\n"
        f"| Tags | {tags} |\n"
        f"| MCP Servers | {mcp} |\n"
        f"| Sub-agents | {subagents} |\n\n"
        f"## Invocation\n\n"
        f"```\n"
        f"sb chat\n"
        f"> /agent run {manifest.slug}\n"
        f"```\n\n"
        f"## Prompt Files\n\n"
        f"- `prompts/system.md` — system prompt\n"
        f"- `prompts/instructions.md` — step-by-step instructions\n"
        f"- `prompts/examples.md` — example conversations (if present)\n"
        f"- `prompts/tool_guides.md` — tool usage guide (if present)\n\n"
        f"## Evaluation\n\n"
        f"Golden tests defined in `eval/golden.yaml`.\n"
    )
