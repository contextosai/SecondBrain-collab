"""Validation helpers for AgentBuilder registration payloads."""

from __future__ import annotations

import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import PurePosixPath
from typing import Any, Literal

from .catalog import (
    ADVISORY_READ_ONLY_BLOCKED_TOOLS,
    ADVISORY_READ_ONLY_TAG,
    CAPABILITY_CATALOG_TAG,
)
from .models import AgentManifest, PromptPackManifest

Severity = Literal["error", "warning"]

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_TOOL_NAME_SEPARATOR_RE = re.compile(r"[^a-z0-9]+")
_NORMALIZED_ADVISORY_READ_ONLY_BLOCKED_TOOLS = frozenset(
    _TOOL_NAME_SEPARATOR_RE.sub("_", tool.lower()).strip("_")
    for tool in ADVISORY_READ_ONLY_BLOCKED_TOOLS
)
_ADVISORY_READ_ONLY_BLOCKED_ACTIONS = frozenset(
    {
        "book",
        "checkout",
        "commit",
        "control",
        "create",
        "delete",
        "edit",
        "execute",
        "ingest",
        "merge",
        "mutate",
        "publish",
        "push",
        "remove",
        "reset",
        "schedule",
        "send",
        "stash",
        "store",
        "trade",
        "update",
        "write",
    }
)


@dataclass(frozen=True)
class AgentValidationIssue:
    """One validation issue suitable for CLI and UI rendering."""

    code: str
    field: str
    message: str
    severity: Severity = "error"
    details: dict[str, Any] = dataclass_field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "field": self.field,
            "message": self.message,
            "severity": self.severity,
        }
        if self.details:
            payload["details"] = self.details
        return payload


@dataclass(frozen=True)
class AgentValidationResult:
    """Structured result for an AgentBuilder validation pass."""

    issues: tuple[AgentValidationIssue, ...] = ()

    @property
    def errors(self) -> tuple[AgentValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")

    @property
    def warnings(self) -> tuple[AgentValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "warning")

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": [issue.to_dict() for issue in self.errors],
            "warnings": [issue.to_dict() for issue in self.warnings],
        }

    def raise_for_errors(self) -> None:
        if self.errors:
            raise AgentValidationError(self)


class AgentValidationError(ValueError):
    """Raised when an agent registration payload fails validation."""

    def __init__(self, result: AgentValidationResult) -> None:
        self.result = result
        joined = "; ".join(f"{issue.field}: {issue.message}" for issue in result.errors)
        super().__init__(joined or "Agent validation failed")

    @property
    def errors(self) -> tuple[AgentValidationIssue, ...]:
        return self.result.errors

    def to_dict(self) -> dict[str, Any]:
        return self.result.to_dict()


def validate_agent_registration(
    manifest: AgentManifest,
    prompt_pack: PromptPackManifest | None = None,
    *,
    prompt_contents: dict[str, str] | None = None,
    registry: Any | None = None,
) -> AgentValidationResult:
    """Validate an agent registration payload before writing it.

    The checks intentionally stay semantic rather than provider-specific:
    malformed identifiers, unsafe prompt paths, mismatched prompt packs, invalid
    runtime limits, and broken subagent references are errors. Sparse metadata
    such as missing tags or intents remains a warning so existing minimal agent
    registrations can keep working.
    """
    issues: list[AgentValidationIssue] = []

    _validate_manifest_identity(manifest, issues)
    _validate_runtime(manifest, issues)
    _validate_capabilities(manifest, issues)
    _validate_tools(manifest, issues)
    _validate_subagents(manifest, issues, registry=registry)
    if prompt_pack is not None:
        _validate_prompt_pack(manifest, prompt_pack, prompt_contents, issues)
    elif prompt_contents:
        _issue(
            issues,
            "prompt_pack.missing",
            "prompt_pack",
            "Prompt contents were provided without a PromptPackManifest.",
        )
    return AgentValidationResult(tuple(issues))


def _validate_manifest_identity(
    manifest: AgentManifest,
    issues: list[AgentValidationIssue],
) -> None:
    _require_nonblank(issues, "manifest.id", manifest.id, "manifest.id.empty")
    _require_nonblank(issues, "manifest.name", manifest.name, "manifest.name.empty")
    _require_nonblank(issues, "manifest.slug", manifest.slug, "manifest.slug.empty")
    _require_nonblank(issues, "manifest.version", manifest.version, "manifest.version.empty")
    _require_nonblank(
        issues,
        "manifest.entrypoint",
        manifest.entrypoint,
        "manifest.entrypoint.empty",
    )

    for field, value in [
        ("manifest.id", manifest.id),
        ("manifest.slug", manifest.slug),
        ("manifest.version", manifest.version),
        ("manifest.entrypoint", manifest.entrypoint),
    ]:
        if value and _CONTROL_RE.search(value):
            _issue(issues, f"{field}.control_chars", field, "Value contains control characters.")

    if manifest.id and not _ID_RE.match(manifest.id):
        _issue(
            issues,
            "manifest.id.invalid",
            "manifest.id",
            "Agent id must start with an alphanumeric character and contain no whitespace.",
            {"value": manifest.id},
        )
    if manifest.slug and (
        "/" in manifest.slug or "\\" in manifest.slug or manifest.slug.strip() != manifest.slug
    ):
        _issue(
            issues,
            "manifest.slug.invalid",
            "manifest.slug",
            "Agent slug must not contain path separators or leading/trailing whitespace.",
            {"value": manifest.slug},
        )


def _validate_runtime(manifest: AgentManifest, issues: list[AgentValidationIssue]) -> None:
    if manifest.runtime.max_turns < 1:
        _issue(
            issues,
            "runtime.max_turns.invalid",
            "manifest.runtime.max_turns",
            "max_turns must be at least 1.",
            {"value": manifest.runtime.max_turns},
        )
    if manifest.runtime.timeout_s < 1:
        _issue(
            issues,
            "runtime.timeout_s.invalid",
            "manifest.runtime.timeout_s",
            "timeout_s must be at least 1.",
            {"value": manifest.runtime.timeout_s},
        )
    if manifest.runtime.token_budget is not None and manifest.runtime.token_budget < 1:
        _issue(
            issues,
            "runtime.token_budget.invalid",
            "manifest.runtime.token_budget",
            "token_budget must be positive when set.",
            {"value": manifest.runtime.token_budget},
        )
    _check_string_list(
        issues,
        "manifest.runtime.model_policy",
        manifest.runtime.model_policy,
        blank_code="runtime.model_policy.blank",
        duplicate_code="runtime.model_policy.duplicate",
        duplicate_severity="warning",
    )


def _validate_capabilities(
    manifest: AgentManifest,
    issues: list[AgentValidationIssue],
) -> None:
    if not manifest.capabilities.intents:
        _issue(
            issues,
            "capabilities.intents.missing",
            "manifest.capabilities.intents",
            "Agent has no declared intents; discovery by intent will not work.",
            severity="warning",
        )
    _check_string_list(
        issues,
        "manifest.capabilities.intents",
        manifest.capabilities.intents,
        blank_code="capabilities.intents.blank",
        duplicate_code="capabilities.intents.duplicate",
        duplicate_severity="warning",
    )
    _check_string_list(
        issues,
        "manifest.capabilities.tags",
        manifest.capabilities.tags,
        blank_code="capabilities.tags.blank",
        duplicate_code="capabilities.tags.duplicate",
        duplicate_severity="warning",
    )
    _check_string_list(
        issues,
        "manifest.capabilities.domains",
        manifest.capabilities.domains,
        blank_code="capabilities.domains.blank",
        duplicate_code="capabilities.domains.duplicate",
        duplicate_severity="warning",
    )
    _check_string_list(
        issues,
        "manifest.capabilities.patterns",
        manifest.capabilities.patterns,
        blank_code="capabilities.patterns.blank",
        duplicate_code="capabilities.patterns.duplicate",
        duplicate_severity="warning",
    )
    _check_string_list(
        issues,
        "manifest.capabilities.modalities",
        manifest.capabilities.modalities,
        blank_code="capabilities.modalities.blank",
        duplicate_code="capabilities.modalities.duplicate",
        duplicate_severity="warning",
    )
    if manifest.capabilities.safety_profile and _CONTROL_RE.search(
        manifest.capabilities.safety_profile
    ):
        _issue(
            issues,
            "capabilities.safety_profile.control_chars",
            "manifest.capabilities.safety_profile",
            "Value contains control characters.",
        )
    _check_mapping(
        issues,
        "manifest.capabilities.io_contract.inputs",
        manifest.capabilities.io_contract.inputs,
    )
    _check_mapping(
        issues,
        "manifest.capabilities.io_contract.outputs",
        manifest.capabilities.io_contract.outputs,
    )


def _validate_tools(manifest: AgentManifest, issues: list[AgentValidationIssue]) -> None:
    _check_string_list(
        issues,
        "manifest.tools.tool_allowlist",
        manifest.tools.tool_allowlist,
        blank_code="tools.tool_allowlist.blank",
        duplicate_code="tools.tool_allowlist.duplicate",
        duplicate_severity="warning",
    )
    for idx, server in enumerate(manifest.tools.mcp_servers):
        prefix = f"manifest.tools.mcp_servers[{idx}]"
        _require_nonblank(
            issues, f"{prefix}.server_name", server.server_name, "tools.mcp.server_name.empty"
        )
        if server.rate_limit_rps is not None and server.rate_limit_rps <= 0:
            _issue(
                issues,
                "tools.mcp.rate_limit.invalid",
                f"{prefix}.rate_limit_rps",
                "MCP server rate_limit_rps must be positive when set.",
                {"value": server.rate_limit_rps},
            )
        _check_string_list(
            issues,
            f"{prefix}.tools",
            server.tools,
            blank_code="tools.mcp.tools.blank",
            duplicate_code="tools.mcp.tools.duplicate",
            duplicate_severity="warning",
        )
    _check_mapping(issues, "manifest.tools.tool_policies", manifest.tools.tool_policies)
    _validate_advisory_read_only_tools(manifest, issues)


def _validate_advisory_read_only_tools(
    manifest: AgentManifest,
    issues: list[AgentValidationIssue],
) -> None:
    tags = set(manifest.capabilities.tags)
    safety_profile = str(manifest.capabilities.safety_profile or "").strip()
    is_advisory = (
        ADVISORY_READ_ONLY_TAG in tags
        or CAPABILITY_CATALOG_TAG in tags
        or safety_profile == "advisory_read_only"
        or bool(manifest.tools.tool_policies.get("advisory_read_only"))
    )
    if not is_advisory:
        return

    if not manifest.tools.tool_allowlist:
        _issue(
            issues,
            "tools.advisory_read_only.allowlist_missing",
            "manifest.tools.tool_allowlist",
            "Advisory read-only agents must declare a non-empty local tool allowlist.",
        )
        return

    candidate_tools = list(manifest.tools.tool_allowlist)
    for server in manifest.tools.mcp_servers:
        candidate_tools.extend(server.tools)
    blocked = advisory_read_only_blocked_tools(candidate_tools)
    if blocked:
        _issue(
            issues,
            "tools.advisory_read_only.blocked_tool",
            "manifest.tools",
            "Advisory read-only agents cannot include write-capable or external-action tools.",
            {"blocked_tools": blocked},
        )


def advisory_read_only_blocked_tools(tool_names: list[str]) -> list[str]:
    """Return tool names that violate the advisory/read-only tool policy."""

    blocked: list[str] = []
    for tool_name in tool_names:
        normalized = _normalize_tool_name(tool_name)
        if normalized in _NORMALIZED_ADVISORY_READ_ONLY_BLOCKED_TOOLS:
            blocked.append(tool_name)
            continue
        segments = {segment for segment in normalized.split("_") if segment}
        if segments & _ADVISORY_READ_ONLY_BLOCKED_ACTIONS:
            blocked.append(tool_name)
    return sorted(dict.fromkeys(blocked))


def _normalize_tool_name(tool_name: str) -> str:
    return _TOOL_NAME_SEPARATOR_RE.sub("_", tool_name.lower()).strip("_")


def _validate_subagents(
    manifest: AgentManifest,
    issues: list[AgentValidationIssue],
    *,
    registry: Any | None,
) -> None:
    seen: set[str] = set()
    for idx, child in enumerate(manifest.subagents.children):
        prefix = f"manifest.subagents.children[{idx}]"
        _require_nonblank(
            issues, f"{prefix}.agent_id", child.agent_id, "subagents.child.agent_id.empty"
        )
        if child.agent_id == manifest.id or child.agent_id == manifest.slug:
            _issue(
                issues,
                "subagents.child.self_reference",
                f"{prefix}.agent_id",
                "Agent cannot delegate to itself.",
                {"agent_id": child.agent_id},
            )
        if child.agent_id in seen:
            _issue(
                issues,
                "subagents.child.duplicate",
                f"{prefix}.agent_id",
                "Duplicate subagent reference.",
                {"agent_id": child.agent_id},
                severity="warning",
            )
        seen.add(child.agent_id)

        if (
            child.agent_id
            and registry is not None
            and child.agent_id not in {manifest.id, manifest.slug}
        ):
            try:
                resolved_child = registry.get_agent(child.agent_id)
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                resolved_child = None
                registry_unavailable = True
            else:
                registry_unavailable = False
            if resolved_child is None and not registry_unavailable:
                _issue(
                    issues,
                    "subagents.child.not_found",
                    f"{prefix}.agent_id",
                    "Subagent reference does not resolve to a registered agent.",
                    {"agent_id": child.agent_id},
                )
            if resolved_child is not None and resolved_child.revoked:
                _issue(
                    issues,
                    "subagents.child.revoked",
                    f"{prefix}.agent_id",
                    "Subagent reference resolves to a revoked agent.",
                    {"agent_id": child.agent_id, "agent_urn": resolved_child.agent_urn},
                )

    protocol = manifest.subagents.a2a_protocol
    if protocol.timeout_ms < 1:
        _issue(
            issues,
            "subagents.a2a.timeout.invalid",
            "manifest.subagents.a2a_protocol.timeout_ms",
            "A2A timeout_ms must be at least 1.",
            {"value": protocol.timeout_ms},
        )


def _validate_prompt_pack(
    manifest: AgentManifest,
    prompt_pack: PromptPackManifest,
    prompt_contents: dict[str, str] | None,
    issues: list[AgentValidationIssue],
) -> None:
    _require_nonblank(
        issues, "prompt_pack.pack_id", prompt_pack.pack_id, "prompt_pack.pack_id.empty"
    )
    _require_nonblank(
        issues, "prompt_pack.agent_id", prompt_pack.agent_id, "prompt_pack.agent_id.empty"
    )
    _require_nonblank(
        issues, "prompt_pack.version", prompt_pack.version, "prompt_pack.version.empty"
    )

    if prompt_pack.agent_id != manifest.id:
        _issue(
            issues,
            "prompt_pack.agent_id.mismatch",
            "prompt_pack.agent_id",
            "Prompt pack agent_id must match manifest.id.",
            {"manifest_id": manifest.id, "prompt_pack_agent_id": prompt_pack.agent_id},
        )
    if prompt_pack.version != manifest.version:
        _issue(
            issues,
            "prompt_pack.version.mismatch",
            "prompt_pack.version",
            "Prompt pack version differs from manifest.version.",
            {"manifest_version": manifest.version, "prompt_pack_version": prompt_pack.version},
            severity="warning",
        )

    path_fields = [
        ("system_path", prompt_pack.system_path, True),
        ("instructions_path", prompt_pack.instructions_path, True),
        ("examples_path", prompt_pack.examples_path, False),
        ("tool_guides_path", prompt_pack.tool_guides_path, False),
    ]
    for attr, rel_path, required_content in path_fields:
        if not rel_path:
            continue
        _validate_relative_path(issues, f"prompt_pack.{attr}", rel_path)
        if prompt_contents is None:
            continue
        content = prompt_contents.get(rel_path)
        if content is None:
            _issue(
                issues,
                "prompt_contents.missing",
                f"prompt_contents.{rel_path}",
                "Prompt pack references a file missing from prompt_contents.",
                {"path": rel_path},
            )
        elif not isinstance(content, str):
            _issue(
                issues,
                "prompt_contents.invalid_type",
                f"prompt_contents.{rel_path}",
                "Prompt content values must be strings.",
                {"type": type(content).__name__},
            )
        elif required_content and not content.strip():
            _issue(
                issues,
                "prompt_contents.empty_required",
                f"prompt_contents.{rel_path}",
                "Required prompt content cannot be blank.",
                {"path": rel_path},
            )

    if prompt_contents is None:
        return
    for rel_path, content in prompt_contents.items():
        _validate_relative_path(issues, f"prompt_contents.{rel_path}", rel_path)
        if not isinstance(content, str):
            _issue(
                issues,
                "prompt_contents.invalid_type",
                f"prompt_contents.{rel_path}",
                "Prompt content values must be strings.",
                {"type": type(content).__name__},
            )


def _validate_relative_path(
    issues: list[AgentValidationIssue],
    field: str,
    rel_path: str,
) -> None:
    ref = rel_path.strip()
    if not ref:
        _issue(issues, "path.empty", field, "Path cannot be blank.")
        return
    if "\\" in ref:
        _issue(issues, "path.separator.invalid", field, "Path must use POSIX separators.")
    scheme, path_ref = _split_prompt_path_ref(ref)
    if scheme is None and "://" in ref:
        _issue(
            issues,
            "path.scheme.unsupported",
            field,
            "Prompt paths only support file://, repo://, state://, or relative paths.",
            {"path": rel_path},
        )
        return
    if not path_ref.strip():
        _issue(issues, "path.empty", field, "Path cannot be blank.")
        return
    path = PurePosixPath(path_ref)
    if path.is_absolute() or ".." in path.parts:
        _issue(
            issues,
            "path.unsafe",
            field,
            "Path must stay inside its declared base directory.",
            {"path": rel_path},
        )


def _split_prompt_path_ref(ref: str) -> tuple[str | None, str]:
    for scheme in ("file://", "repo://", "state://"):
        if ref.startswith(scheme):
            suffix = ref[len(scheme) :]
            if scheme in {"repo://", "state://"}:
                suffix = suffix.lstrip("/")
            return scheme[:-3], suffix
    return None, ref


def _check_string_list(
    issues: list[AgentValidationIssue],
    field: str,
    values: list[str],
    *,
    blank_code: str,
    duplicate_code: str,
    duplicate_severity: Severity,
) -> None:
    seen: set[str] = set()
    for idx, value in enumerate(values):
        item_field = f"{field}[{idx}]"
        if not value.strip():
            _issue(issues, blank_code, item_field, "Value cannot be blank.")
            continue
        if _CONTROL_RE.search(value):
            _issue(
                issues,
                f"{blank_code}.control_chars",
                item_field,
                "Value contains control characters.",
            )
        if value in seen:
            _issue(
                issues,
                duplicate_code,
                item_field,
                "Duplicate value.",
                {"value": value},
                severity=duplicate_severity,
            )
        seen.add(value)


def _check_mapping(
    issues: list[AgentValidationIssue],
    field: str,
    values: dict[str, Any],
) -> None:
    for key, value in values.items():
        if not str(key).strip():
            _issue(issues, f"{field}.blank_key", field, "Mapping keys cannot be blank.")
        if _CONTROL_RE.search(str(key)):
            _issue(
                issues,
                f"{field}.key_control_chars",
                field,
                "Mapping key contains control characters.",
            )
        if isinstance(value, str) and _CONTROL_RE.search(value):
            _issue(
                issues,
                f"{field}.value_control_chars",
                f"{field}.{key}",
                "Mapping value contains control characters.",
            )


def _require_nonblank(
    issues: list[AgentValidationIssue],
    field: str,
    value: str | None,
    code: str,
) -> None:
    if value is None or not value.strip():
        _issue(issues, code, field, "Value is required.")


def _issue(
    issues: list[AgentValidationIssue],
    code: str,
    field: str,
    message: str,
    details: dict[str, Any] | None = None,
    *,
    severity: Severity = "error",
) -> None:
    issues.append(
        AgentValidationIssue(
            code=code,
            field=field,
            message=message,
            severity=severity,
            details=details or {},
        )
    )
