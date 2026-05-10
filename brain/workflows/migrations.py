"""Workflow payload migration helpers (spec compatibility)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

_CURRENT_SPEC_VERSION = "1.0"


def upgrade_payload(
    payload: dict[str, Any],
    *,
    from_version: str | None = None,
    to_version: str = _CURRENT_SPEC_VERSION,
) -> dict[str, Any]:
    """Upgrade legacy payload variants into the current schema shape."""
    upgraded = deepcopy(payload)
    _ = from_version

    # Legacy compatibility aliases.
    if "tool_policy" not in upgraded and "policy" in upgraded:
        upgraded["tool_policy"] = upgraded.get("policy")

    if "outputs" not in upgraded and "output" in upgraded:
        raw_output = upgraded.get("output")
        if isinstance(raw_output, list):
            upgraded["outputs"] = raw_output
        elif isinstance(raw_output, dict):
            upgraded["outputs"] = [raw_output]

    compat = upgraded.get("compat")
    if not isinstance(compat, dict):
        compat = {}
    if "deprecated" not in compat:
        compat["deprecated"] = False
    upgraded["compat"] = compat

    spec_version = str(upgraded.get("spec_version") or to_version)
    if spec_version.startswith("0."):
        # Backward-compat adapter for early drafts with a shorthand 'validate' key.
        raw_validations = upgraded.get("validate")
        if raw_validations and "validations" not in upgraded:
            upgraded["validations"] = raw_validations
    upgraded["spec_version"] = to_version

    return upgraded


def downgrade_payload(
    payload: dict[str, Any],
    *,
    to_version: str,
    from_version: str | None = None,
) -> dict[str, Any]:
    """Downgrade helper retained for future version branches."""
    _ = (to_version, from_version)
    return deepcopy(payload)
