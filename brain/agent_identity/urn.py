"""Canonical identifiers for SecondBrain software agents."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

DEFAULT_AGENT_NAMESPACE = "secondbrain"
DEFAULT_AGENT_VERSION = "0.1.0"

_NAMESPACE_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_AGENT_URN_RE = re.compile(
    r"^agent:(?P<namespace>[a-z][a-z0-9_-]*)/"
    r"(?P<slug>[a-z0-9][a-z0-9._-]*)@"
    r"(?P<version>[A-Za-z0-9][A-Za-z0-9._+-]*)$"
)


class AgentURN(BaseModel):
    """Stable, parseable agent identifier.

    The wire format is ``agent:<namespace>/<slug>@<version>``. It is scoped to
    software agents only, leaving ``brain.identity`` free for semantic memory
    identifiers.
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    namespace: str = DEFAULT_AGENT_NAMESPACE
    slug: str
    version: str = DEFAULT_AGENT_VERSION

    @field_validator("namespace")
    @classmethod
    def _validate_namespace(cls, value: str) -> str:
        if not _NAMESPACE_RE.fullmatch(value):
            raise ValueError(f"Invalid agent namespace: {value!r}")
        return value

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        if not _SLUG_RE.fullmatch(value):
            raise ValueError(f"Invalid agent slug: {value!r}")
        return value

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        if not _VERSION_RE.fullmatch(value):
            raise ValueError(f"Invalid agent version: {value!r}")
        return value

    def __str__(self) -> str:
        return f"agent:{self.namespace}/{self.slug}@{self.version}"


def slugify_agent_name(value: str) -> str:
    """Return a manifest-compatible lowercase slug for an agent name."""

    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "agent"


def parse_agent_urn(value: str | AgentURN) -> AgentURN:
    """Parse a canonical agent URN."""

    if isinstance(value, AgentURN):
        return value
    match = _AGENT_URN_RE.fullmatch(value.strip())
    if not match:
        raise ValueError(f"Invalid agent URN: {value!r}")
    return AgentURN(
        namespace=match.group("namespace"),
        slug=match.group("slug"),
        version=match.group("version"),
    )


def agent_urn_from_manifest(
    manifest: Any,
    *,
    namespace: str = DEFAULT_AGENT_NAMESPACE,
    default_version: str = DEFAULT_AGENT_VERSION,
) -> AgentURN:
    """Build a canonical URN from an AgentManifest-like object."""

    raw_slug = str(
        getattr(manifest, "slug", "")
        or getattr(manifest, "name", "")
        or getattr(manifest, "id", "")
        or "agent"
    )
    slug = raw_slug if _SLUG_RE.fullmatch(raw_slug) else slugify_agent_name(raw_slug)
    version = str(getattr(manifest, "version", "") or default_version).strip()
    return AgentURN(namespace=namespace, slug=slug, version=version)
