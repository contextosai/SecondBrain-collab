"""Models and lifecycle helpers for governed actions."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class ActionStatus(str, Enum):
    """Durable lifecycle states for governed work."""

    DRAFTED = "drafted"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    EXECUTED = "executed"
    DENIED = "denied"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ApprovalStatus(str, Enum):
    """Human or policy approval state attached to an action."""

    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"


class ActionClass(str, Enum):
    """Policy-facing side-effect class for a governed action."""

    READ_ONLY = "read_only"
    LOCAL_WRITE = "local_write"
    EXTERNAL_SIDE_EFFECT = "external_side_effect"
    SENSITIVE_DESTRUCTIVE = "sensitive_destructive"


ACTION_STATUS_VALUES = {item.value for item in ActionStatus}
APPROVAL_STATUS_VALUES = {item.value for item in ApprovalStatus}
ACTION_CLASS_VALUES = {item.value for item in ActionClass}
TERMINAL_ACTION_STATUSES = {
    ActionStatus.EXECUTED.value,
    ActionStatus.DENIED.value,
    ActionStatus.FAILED.value,
    ActionStatus.CANCELLED.value,
}

_KNOWN_ACTION_CLASSES: dict[str, ActionClass] = {
    "a2a_publish": ActionClass.EXTERNAL_SIDE_EFFECT,
    "commitment_reminder": ActionClass.EXTERNAL_SIDE_EFFECT,
    "draft_create": ActionClass.LOCAL_WRITE,
    "draft_send": ActionClass.EXTERNAL_SIDE_EFFECT,
    "x_publish_post": ActionClass.EXTERNAL_SIDE_EFFECT,
}

_DESTRUCTIVE_MARKERS = (
    "archive",
    "cancel",
    "close",
    "delete",
    "destroy",
    "drop",
    "purge",
    "remove",
    "reset",
    "wipe",
)
_EXTERNAL_MARKERS = (
    "a2a",
    "gmail",
    "mcp",
    "notify",
    "ping",
    "post",
    "publish",
    "send",
    "slack",
    "webhook",
)
_LOCAL_WRITE_MARKERS = (
    "create",
    "draft",
    "emit",
    "export",
    "memo",
    "persist",
    "queue",
    "report",
    "update",
    "write",
)
_READ_ONLY_MARKERS = (
    "brief",
    "inspect",
    "list",
    "query",
    "review",
    "search",
    "show",
    "summarize",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_terminal_status(status: str) -> bool:
    return str(status) in TERMINAL_ACTION_STATUSES


def classify_action(action_type: str, metadata: dict[str, Any] | None = None) -> str:
    """Return a conservative policy class for an action type.

    Unknown governed actions default to external side effects because the
    ledger's job is to keep side-effecting work auditable.
    """

    metadata = metadata or {}
    explicit = str(metadata.get("action_class") or "").strip()
    if explicit in ACTION_CLASS_VALUES:
        return explicit

    normalized = str(action_type or "").strip().lower().replace("-", "_")
    if normalized in _KNOWN_ACTION_CLASSES:
        return _KNOWN_ACTION_CLASSES[normalized].value
    if any(marker in normalized for marker in _DESTRUCTIVE_MARKERS):
        return ActionClass.SENSITIVE_DESTRUCTIVE.value
    if any(marker in normalized for marker in _EXTERNAL_MARKERS):
        return ActionClass.EXTERNAL_SIDE_EFFECT.value
    if any(marker in normalized for marker in _LOCAL_WRITE_MARKERS):
        return ActionClass.LOCAL_WRITE.value
    if any(marker in normalized for marker in _READ_ONLY_MARKERS):
        return ActionClass.READ_ONLY.value
    return ActionClass.EXTERNAL_SIDE_EFFECT.value


def normalize_lifecycle(
    *,
    status: str,
    requires_approval: bool,
    approval_status: str,
) -> tuple[str, bool, str]:
    """Normalize coupled action and approval lifecycle fields."""

    status_value = _validate_choice("status", status, ACTION_STATUS_VALUES)
    approval_value = _validate_choice(
        "approval_status",
        approval_status,
        APPROVAL_STATUS_VALUES,
    )

    if status_value == ActionStatus.PENDING_APPROVAL.value:
        requires_approval = True
        if approval_value == ApprovalStatus.NOT_REQUIRED.value:
            approval_value = ApprovalStatus.PENDING.value

    if requires_approval and approval_value == ApprovalStatus.NOT_REQUIRED.value:
        approval_value = ApprovalStatus.PENDING.value
        if status_value == ActionStatus.DRAFTED.value:
            status_value = ActionStatus.PENDING_APPROVAL.value

    if status_value == ActionStatus.DENIED.value:
        requires_approval = True
        approval_value = ApprovalStatus.DENIED.value

    if status_value in {ActionStatus.APPROVED.value, ActionStatus.EXECUTED.value}:
        if requires_approval:
            approval_value = ApprovalStatus.APPROVED.value
        elif approval_value == ApprovalStatus.PENDING.value:
            approval_value = ApprovalStatus.NOT_REQUIRED.value

    if not requires_approval and approval_value == ApprovalStatus.PENDING.value:
        approval_value = ApprovalStatus.NOT_REQUIRED.value

    return status_value, requires_approval, approval_value


def enrich_metadata(action_type: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    enriched = dict(metadata or {})
    enriched.setdefault("action_class", classify_action(action_type, enriched))
    return enriched


def _validate_choice(field_name: str, value: str, allowed: set[str]) -> str:
    value = str(value or "").strip()
    if value not in allowed:
        allowed_text = ", ".join(sorted(allowed))
        raise ValueError(f"{field_name} must be one of: {allowed_text}")
    return value


class GovernedActionRecord(BaseModel):
    action_id: str = ""
    action_type: str
    title: str
    target: str = ""
    status: str = "drafted"
    requires_approval: bool = False
    approval_gate: Optional[str] = None
    approval_status: str = "not_required"
    policy_level: str = "advisor"
    trace_id: str = ""
    source_type: str = ""
    source_ref: str = ""
    result_ref: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    executed_at: Optional[str] = None

    @field_validator(
        "action_id",
        "action_type",
        "title",
        "target",
        "status",
        "approval_gate",
        "approval_status",
        "policy_level",
        "trace_id",
        "source_type",
        "source_ref",
        "result_ref",
        "created_at",
        "updated_at",
        "executed_at",
        mode="before",
    )
    @classmethod
    def _clean_optional_strings(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("action_type", "title")
    @classmethod
    def _required_text(cls, value: str) -> str:
        if not value:
            raise ValueError("field is required")
        return value

    @field_validator("status")
    @classmethod
    def _valid_status(cls, value: str) -> str:
        return _validate_choice("status", value, ACTION_STATUS_VALUES)

    @field_validator("approval_status")
    @classmethod
    def _valid_approval_status(cls, value: str) -> str:
        return _validate_choice("approval_status", value, APPROVAL_STATUS_VALUES)

    @field_validator("metadata")
    @classmethod
    def _metadata_must_be_object(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("metadata must be a JSON object")
        return value

    @model_validator(mode="after")
    def _consistent_lifecycle(self) -> GovernedActionRecord:
        normalized = normalize_lifecycle(
            status=self.status,
            requires_approval=self.requires_approval,
            approval_status=self.approval_status,
        )
        self.status, self.requires_approval, self.approval_status = normalized
        self.metadata = enrich_metadata(self.action_type, self.metadata)
        if self.status == ActionStatus.EXECUTED.value and not self.executed_at:
            self.executed_at = self.updated_at or utc_now_iso()
        return self
