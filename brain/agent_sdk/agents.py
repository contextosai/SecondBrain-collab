"""Programmatic loader for `.claude/agents/*.md` → `dict[str, AgentDefinition]`.

Lets the runner register every project subagent at runtime without depending on
the SDK's filesystem-loading codepath. Useful for tests and headless callers
that set `setting_sources=None`.

Frontmatter format expected:

    ---
    name: agent-name
    description: One-line description.
    tools: Tool1 Tool2 Tool3
    ---
    Body becomes the `prompt` field.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text.strip()
    raw, body = m.group(1), m.group(2)
    meta: dict[str, str] = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        meta[key.strip().lower()] = value.strip()
    return meta, body.strip()


def _split_tools(value: str | None) -> list[str] | None:
    if not value:
        return None
    parts = [p.strip() for p in re.split(r"[\s,]+", value) if p.strip()]
    return parts or None


def load_claude_md_agents(
    agents_dir: Path | None = None,
) -> dict[str, Any]:
    """Parse all ``.claude/agents/*.md`` files into ``AgentDefinition`` instances.

    Returns an empty dict when the directory is missing or no agents parse
    successfully. The SDK is imported lazily so this module is safe to import
    in environments where claude_agent_sdk isn't installed.
    """
    from claude_agent_sdk.types import AgentDefinition

    target = (agents_dir or (REPO_ROOT / ".claude" / "agents")).resolve()
    if not target.is_dir():
        return {}

    agents: dict[str, Any] = {}
    for path in sorted(target.glob("*.md")):
        try:
            meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.debug("skip %s: %s", path, exc)
            continue
        name = meta.get("name") or path.stem
        description = meta.get("description") or ""
        tools = _split_tools(meta.get("tools"))
        if not description or not body:
            logger.debug("skip %s: missing description/body", path)
            continue
        agents[name] = AgentDefinition(
            description=description,
            prompt=body,
            tools=tools,
        )
    return agents
