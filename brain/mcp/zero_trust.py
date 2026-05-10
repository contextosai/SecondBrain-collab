"""Zero-trust validation for configured MCP servers."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from brain.adapters.mcp.stdio_security import validate_stdio_command

_SHA256_RE = re.compile(r"^(sha256:)?[0-9a-fA-F]{64}$")
_CONSENT_VALUES = {"approved", "accepted", "granted", "operator-approved"}


def effective_stdio_allowlist(settings: Any, server: Any) -> tuple[str, ...]:
    """Return the reviewed stdio command allowlist for one server."""
    global_allowed = getattr(settings.control_plane, "mcp_stdio_allowed_commands", ()) or ()
    server_allowed = getattr(server, "stdio_allowed_commands", ()) or ()
    return _dedupe([*server_allowed, *global_allowed])


def stdio_zero_trust_violations(settings: Any, server: Any) -> tuple[str, ...]:
    """Return launch-blocking zero-trust violations for an enabled stdio server."""
    if not getattr(server, "enabled", False) or getattr(server, "transport", "") != "stdio":
        return ()

    violations: list[str] = []
    try:
        validate_stdio_command(
            server_name=str(getattr(server, "server_id", "")),
            command=getattr(server, "command", None),
            allowed_commands=effective_stdio_allowlist(settings, server),
            require_allowlist=True,
        )
    except ValueError as exc:
        violations.append(str(exc))

    digest = str(getattr(server, "manifest_digest", "") or "").strip()
    signature = str(getattr(server, "manifest_signature", "") or "").strip()
    if not digest:
        violations.append("missing signed MCP manifest digest")
    elif _SHA256_RE.match(digest) is None:
        violations.append("MCP manifest digest must be sha256:<64 hex> or a 64 hex digest")
    if not signature:
        violations.append("missing signed MCP manifest signature")

    sandbox_profile = str(getattr(server, "sandbox_profile", "") or "").strip().lower()
    if sandbox_profile in {"", "none", "off", "disabled"}:
        violations.append("stdio MCP execution requires a sandbox profile")

    consent_required = bool(getattr(server, "client_consent_required", True))
    consent = str(getattr(server, "client_consent", "") or "").strip().lower()
    if consent_required and consent not in _CONSENT_VALUES:
        violations.append("missing per-client consent for stdio MCP server")

    return tuple(violations)


def first_stdio_zero_trust_error(settings: Any, server: Any) -> str:
    """Return the first launch-blocking zero-trust error, if any."""
    violations = stdio_zero_trust_violations(settings, server)
    return violations[0] if violations else ""


def _dedupe(values: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return tuple(out)
