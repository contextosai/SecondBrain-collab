"""Semantic ID generation, parsing, and validation."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

SID_RE = re.compile(
    r"^sid:(?P<namespace>[a-z0-9_\-]+):(?P<entity_type>[a-z0-9_\-]+):v(?P<version>[1-9][0-9]*):(?P<slug>[a-z0-9_\-]+):(?P<suffix>[a-f0-9]{8,16})$"
)


@dataclass(frozen=True)
class SemanticID:
    namespace: str
    entity_type: str
    version: int
    slug: str
    suffix: str

    def __str__(self) -> str:
        return f"sid:{self.namespace}:{self.entity_type}:v{self.version}:{self.slug}:{self.suffix}"


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return cleaned or "item"


def generate_semantic_id(
    namespace: str,
    entity_type: str,
    label: str,
    *,
    version: int = 1,
    stable_key: str | None = None,
) -> str:
    """Generate a deterministic semantic ID from namespace/type/label."""
    slug = _slugify(label)
    material = stable_key or f"{namespace}:{entity_type}:{slug}:v{version}"
    suffix = hashlib.sha1(material.encode("utf-8")).hexdigest()[:12]
    sid = SemanticID(
        namespace=_slugify(namespace).replace("-", "_"),
        entity_type=_slugify(entity_type).replace("-", "_"),
        version=version,
        slug=slug,
        suffix=suffix,
    )
    return str(sid)


def parse_semantic_id(value: str) -> SemanticID:
    match = SID_RE.match(value.strip())
    if not match:
        raise ValueError(f"Invalid semantic ID: {value}")
    return SemanticID(
        namespace=match.group("namespace"),
        entity_type=match.group("entity_type"),
        version=int(match.group("version")),
        slug=match.group("slug"),
        suffix=match.group("suffix"),
    )


def is_valid_semantic_id(value: str) -> bool:
    return SID_RE.match(value.strip()) is not None
