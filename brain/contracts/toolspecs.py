"""Shared function-tool specs used across agent and runtime adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from brain.kernel.contracts import SafetyClass, ToolArgSchema
from brain.kernel.contracts import ToolSpec as KernelToolSpec

ToolFn = Callable[[dict[str, Any]], dict[str, Any]]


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

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }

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
