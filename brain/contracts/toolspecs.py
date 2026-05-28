"""Shared function-tool specs used across agent and runtime adapters."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from brain.kernel.contracts import (
    SafetyClass,
    ToolArgSchema,
    ToolCapabilities,
    stable_contract_value,
)
from brain.kernel.contracts import ToolSpec as KernelToolSpec

ToolFn = Callable[[dict[str, Any]], dict[str, Any]]

_CONTRACT_METADATA_KEYS = (
    "adapter_kind",
    "approval_reason",
    "capability",
    "capability_class",
    "graph_permissions",
    "kernel_tool_id",
    "required_identity_scopes",
    "risk_tags",
    "risk_tier",
    "side_effect_level",
    "tool_family",
    "transport",
    "workflow_or_app",
)


def _json_schema_to_arg_schemas(parameters: dict[str, Any]) -> list[ToolArgSchema]:
    properties = parameters.get("properties")
    if not isinstance(properties, dict):
        return []
    required = set(parameters.get("required") or [])
    schemas: list[ToolArgSchema] = []
    for name, config in properties.items():
        if not isinstance(config, dict):
            config = {}
        arg_type = str(config.get("type") or "string")
        default = config.get("default")
        schemas.append(
            ToolArgSchema(
                name=str(name),
                type=arg_type,
                required=name in required,
                description=str(config.get("description") or ""),
                default=default,
            )
        )
    return schemas


@dataclass
class FunctionToolSpec:
    """Provider-facing function tool spec with optional kernel metadata."""

    name: str
    description: str
    parameters: dict[str, Any]
    fn: ToolFn | None = None
    safety_class: SafetyClass = SafetyClass.READ_ONLY
    idempotent: bool = True
    kernel_tool_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    surface_contract: dict[str, Any] | None = None
    # Optional explicit capability hints. When None, the kernel ToolSpec
    # produced by :meth:`to_kernel_spec` derives them from ``safety_class``
    # via :meth:`ToolCapabilities.from_safety_class`.
    capabilities: ToolCapabilities | None = None

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }

    def contract_payload(self) -> dict[str, Any]:
        """Return stable provider-facing fields covered by the contract hash."""

        metadata = {
            key: self.metadata[key]
            for key in _CONTRACT_METADATA_KEYS
            if key in self.metadata and self.metadata[key] is not None
        }
        surface_contract = (
            dict(self.surface_contract) if isinstance(self.surface_contract, dict) else {}
        )
        return stable_contract_value(
            {
                "schema_version": "sb-function-tool-contract/v1",
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
                "safety_class": self.safety_class,
                "idempotent": self.idempotent,
                "kernel_tool_id": self.kernel_tool_id or "",
                "metadata": metadata,
                "surface_contract": surface_contract,
            }
        )

    def contract_fingerprint(self) -> str:
        """Return a deterministic hash for the provider-facing tool contract."""

        payload = json.dumps(
            self.contract_payload(),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        return f"sha256:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"

    @property
    def is_write(self) -> bool:
        return self.safety_class in {
            SafetyClass.LOCAL_WRITE,
            SafetyClass.NETWORK,
            SafetyClass.DESTRUCTIVE,
        }

    def to_kernel_spec(
        self,
        *,
        tool_id: str | None = None,
        name: str | None = None,
        allowlisted_agents: list[str] | None = None,
        requires_permission: list[str] | None = None,
    ) -> KernelToolSpec:
        kernel_tool_id = tool_id or self.kernel_tool_id or self.name
        return KernelToolSpec(
            tool_id=kernel_tool_id,
            name=name or self.name,
            description=self.description,
            safety_class=self.safety_class,
            idempotent=self.idempotent,
            args_schema=_json_schema_to_arg_schemas(self.parameters),
            requires_permission=list(requires_permission or []),
            allowlisted_agents=list(allowlisted_agents or []),
            metadata=dict(self.metadata or {}),
            capabilities=self.capabilities,
        )

    @classmethod
    def from_kernel_spec(
        cls,
        spec: KernelToolSpec,
        *,
        parameters: dict[str, Any] | None = None,
        fn: ToolFn | None = None,
        name: str | None = None,
        metadata: dict[str, Any] | None = None,
        surface_contract: dict[str, Any] | None = None,
    ) -> "FunctionToolSpec":
        if parameters is None:
            properties = {}
            required: list[str] = []
            for arg in spec.args_schema:
                properties[arg.name] = {
                    "type": arg.type,
                    "description": arg.description,
                }
                if arg.default is not None:
                    properties[arg.name]["default"] = arg.default
                if arg.required:
                    required.append(arg.name)
            parameters = {"type": "object", "properties": properties}
            if required:
                parameters["required"] = required
        return cls(
            name=name or spec.name,
            description=spec.description,
            parameters=parameters,
            fn=fn,
            safety_class=spec.safety_class,
            idempotent=spec.idempotent,
            kernel_tool_id=spec.tool_id,
            metadata=dict(metadata or {}),
            surface_contract=dict(surface_contract) if isinstance(surface_contract, dict) else None,
        )


__all__ = ["FunctionToolSpec", "ToolFn"]
