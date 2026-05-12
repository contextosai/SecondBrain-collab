"""ContextPackManifest — Phase 2 of the ContextOS harness.

Versioned snapshot over a list of :class:`brain.kernel.CompiledContextItem`
(or compatible context-item dicts).  The manifest hashes the contents so
``5.1.0 → 5.2.0`` diffs are deterministic.
"""

from __future__ import annotations

import hashlib
from typing import Any, Iterable

from pydantic import BaseModel, Field


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _item_payload(item: Any) -> tuple[str, str]:
    """Return ``(item_id, content_hash)`` for any context-item-shaped value.

    Supports :class:`brain.kernel.CompiledContextItem`, dicts, and any object
    exposing ``item_id`` + ``content_text``/``body``.
    """
    if isinstance(item, dict):
        item_id = str(item.get("item_id") or item.get("id") or "")
        text = str(item.get("content_text") or item.get("body") or item.get("content") or "")
    else:
        item_id = str(getattr(item, "item_id", "") or getattr(item, "id", ""))
        text = str(
            getattr(item, "content_text", "")
            or getattr(item, "body", "")
            or getattr(item, "content", "")
        )
    return item_id, _hash(text)


class ContextPackManifest(BaseModel):
    """Hashed snapshot of a context pack's items at a specific version."""

    pack_name: str = Field(min_length=1)
    version: str = Field(default="1.0.0")
    item_hashes: dict[str, str] = Field(
        default_factory=dict,
        description="Map of item_id -> sha256(content_text)",
    )
    token_budget: int = 0
    policy_rule_ids: list[str] = Field(default_factory=list)
    tool_allowlist: list[str] = Field(default_factory=list)

    def content_hash(self) -> str:
        """Stable hash of the manifest (independent of insertion order)."""
        body = "\n".join(
            f"{key}={value}" for key, value in sorted(self.item_hashes.items())
        )
        return _hash(f"{self.pack_name}@{self.version}\n{body}")

    @classmethod
    def from_items(
        cls,
        pack_name: str,
        version: str,
        items: Iterable[Any],
        *,
        token_budget: int = 0,
        policy_rule_ids: list[str] | None = None,
        tool_allowlist: list[str] | None = None,
    ) -> "ContextPackManifest":
        hashes: dict[str, str] = {}
        for item in items:
            item_id, content_hash = _item_payload(item)
            if not item_id:
                continue
            hashes[item_id] = content_hash
        return cls(
            pack_name=pack_name,
            version=version,
            item_hashes=hashes,
            token_budget=token_budget,
            policy_rule_ids=list(policy_rule_ids or []),
            tool_allowlist=list(tool_allowlist or []),
        )

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class ManifestDelta(BaseModel):
    """Result of comparing two manifests."""

    base_version: str
    next_version: str
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    changed: list[str] = Field(default_factory=list)
    policy_rules_added: list[str] = Field(default_factory=list)
    policy_rules_removed: list[str] = Field(default_factory=list)
    tools_added: list[str] = Field(default_factory=list)
    tools_removed: list[str] = Field(default_factory=list)
    token_budget_delta: int = 0

    @property
    def is_breaking(self) -> bool:
        return bool(self.removed) or bool(self.policy_rules_removed)

    def summary(self) -> str:
        return (
            f"{self.base_version}→{self.next_version}: "
            f"+{len(self.added)}/-{len(self.removed)}/~{len(self.changed)} items; "
            f"policy +{len(self.policy_rules_added)}/-{len(self.policy_rules_removed)}; "
            f"tools +{len(self.tools_added)}/-{len(self.tools_removed)}; "
            f"token_budget Δ{self.token_budget_delta}"
        )


def diff_manifests(base: ContextPackManifest, nxt: ContextPackManifest) -> ManifestDelta:
    """Compute the item / policy / tool delta between two manifests."""

    base_ids = set(base.item_hashes)
    next_ids = set(nxt.item_hashes)
    added = sorted(next_ids - base_ids)
    removed = sorted(base_ids - next_ids)
    changed = sorted(
        item_id
        for item_id in base_ids & next_ids
        if base.item_hashes[item_id] != nxt.item_hashes[item_id]
    )

    base_rules = set(base.policy_rule_ids)
    next_rules = set(nxt.policy_rule_ids)
    base_tools = set(base.tool_allowlist)
    next_tools = set(nxt.tool_allowlist)

    return ManifestDelta(
        base_version=base.version,
        next_version=nxt.version,
        added=added,
        removed=removed,
        changed=changed,
        policy_rules_added=sorted(next_rules - base_rules),
        policy_rules_removed=sorted(base_rules - next_rules),
        tools_added=sorted(next_tools - base_tools),
        tools_removed=sorted(base_tools - next_tools),
        token_budget_delta=nxt.token_budget - base.token_budget,
    )


__all__ = ["ContextPackManifest", "ManifestDelta", "diff_manifests"]
