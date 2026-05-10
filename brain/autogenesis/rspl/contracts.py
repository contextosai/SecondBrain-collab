"""Contract generation — skills.md-style capability sheets per type.

Paper §3.1.2: "the contract can take a skills.md-style form that enumerates
tool actions, arguments, preconditions, and usage constraints."

A contract is a consolidated, up-to-date, LLM-facing description of every
resource of a given type. We keep it deterministic and short so an LLM can
consume it without blowing the prompt budget.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .manager import ContextManager


def render_contract(manager: "ContextManager") -> str:
    """Return a markdown contract for every resource in *manager*."""
    type_label = manager.type.value
    names = sorted(manager.list())
    if not names:
        return f"# {type_label} contract\n\n_No {type_label} resources registered._\n"

    lines = [f"# {type_label} contract", ""]
    for name in names:
        record = manager.version_manager.latest(manager.type, name)
        if record is None:
            continue
        lines.extend(_render_record(record))
    return "\n".join(lines) + "\n"


def _render_record(record) -> list[str]:  # ResourceRecord
    block: list[str] = [f"## `{record.name}` ({record.version})", ""]
    if record.entity.description:
        block.append(record.entity.description.strip())
        block.append("")
    if not record.entity.trainable:
        block.append("> **frozen** — not subject to SEPL evolution")
        block.append("")
    if record.tags:
        block.append(f"- tags: {', '.join(record.tags)}")
    if record.parent_version:
        block.append(f"- parent: `{record.parent_version}`")
    if record.impl_descriptor:
        block.append(f"- impl: `{record.impl_descriptor}`")
    if record.exported_schemas:
        block.append("- schemas:")
        block.append("")
        block.append("```json")
        block.append(json.dumps(record.exported_schemas, indent=2, sort_keys=True))
        block.append("```")
    block.append("")
    return block


__all__ = ["render_contract"]
