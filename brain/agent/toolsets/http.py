"""HTTP and OpenAPI tools backed by saved auth profiles."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from brain.runtime.auth_http import (
    AuthProfileStore,
    build_openapi_request,
    http_request,
    load_openapi_spec,
)

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def _http_profile_surface_kind(
    _registry: "AgentToolRegistry",
    arguments: dict[str, Any] | None,
) -> str:
    if arguments is None:
        return "mixed"
    method = str((arguments or {}).get("method", "GET")).strip().upper()
    return "read" if method in {"GET", "HEAD", "OPTIONS"} else "write"


def _openapi_surface_kind(
    _registry: "AgentToolRegistry",
    arguments: dict[str, Any] | None,
) -> str:
    if arguments is None:
        return "mixed"
    try:
        spec = load_openapi_spec(str((arguments or {}).get("spec_path", "")).strip())
        method, _ = build_openapi_request(
            spec=spec,
            operation_id=str((arguments or {}).get("operation_id", "")).strip(),
            profile=None,
            path_params=(arguments or {}).get("path_params")
            if isinstance((arguments or {}).get("path_params"), dict)
            else None,
            query=(arguments or {}).get("query")
            if isinstance((arguments or {}).get("query"), dict)
            else None,
        )
    except Exception:
        return "write"
    return "read" if str(method).strip().upper() in {"GET", "HEAD", "OPTIONS"} else "write"


def register_http_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["http_profile_request"] = ToolSpec(
        name="http_profile_request",
        description="Make a typed HTTP request using a saved auth profile.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "path": {"type": "string", "description": "Relative path or full URL"},
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "query": {"type": "object"},
                "headers": {"type": "object"},
                "json_body": {},
                "body": {"type": "string"},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 120},
            },
            "required": ["profile", "path"],
        },
        fn=lambda args: _http_profile_request(registry, args),
        surface_contract={
            "default_kind": "mixed",
            "resolver": _http_profile_surface_kind,
            "list_status": "mixed",
            "list_notes": {
                "plan": "read methods enabled; mutating methods blocked",
                "ask": "read methods enabled; mutating methods require confirmation",
                "default": "all methods enabled",
            },
        },
        metadata={"tool_family": "http_profile"},
    )
    registry.tools["openapi_invoke"] = ToolSpec(
        name="openapi_invoke",
        description="Invoke an OpenAPI operationId with path/query/body parameters.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "spec_path": {"type": "string"},
                "operation_id": {"type": "string"},
                "path_params": {"type": "object"},
                "query": {"type": "object"},
                "headers": {"type": "object"},
                "json_body": {},
                "body": {"type": "string"},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 120},
            },
            "required": ["spec_path", "operation_id"],
        },
        fn=lambda args: _openapi_invoke(registry, args),
        surface_contract={
            "default_kind": "mixed",
            "resolver": _openapi_surface_kind,
            "list_status": "mixed",
            "list_notes": {
                "plan": "read operations enabled; mutating operations blocked",
                "ask": "read operations enabled; mutating operations require confirmation",
                "default": "operation safety depends on the resolved HTTP method",
            },
        },
        metadata={"tool_family": "http_profile"},
    )


def _profile_store(registry: "AgentToolRegistry") -> AuthProfileStore:
    return AuthProfileStore(registry.settings.paths.state_dir / "auth_profiles.json")


def _http_profile_request(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    profile_name = str(arguments.get("profile", "")).strip()
    profile = _profile_store(registry).get_profile(profile_name)
    if profile is None:
        return {"error": f"Unknown auth profile: {profile_name}"}
    return http_request(
        profile=profile,
        path_or_url=str(arguments.get("path", "")).strip(),
        method=str(arguments.get("method", "GET")).upper(),
        query=arguments.get("query") if isinstance(arguments.get("query"), dict) else None,
        headers=arguments.get("headers") if isinstance(arguments.get("headers"), dict) else None,
        json_body=arguments.get("json_body"),
        body=arguments.get("body"),
        timeout_s=int(arguments.get("timeout_s") or 30),
    )


def _openapi_invoke(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    profile_name = str(arguments.get("profile", "")).strip()
    profile = _profile_store(registry).get_profile(profile_name) if profile_name else None
    try:
        spec = load_openapi_spec(str(arguments.get("spec_path", "")).strip())
        method, url = build_openapi_request(
            spec=spec,
            operation_id=str(arguments.get("operation_id", "")).strip(),
            profile=profile,
            path_params=arguments.get("path_params")
            if isinstance(arguments.get("path_params"), dict)
            else None,
            query=arguments.get("query") if isinstance(arguments.get("query"), dict) else None,
        )
    except Exception as exc:
        return {"error": str(exc)}
    return http_request(
        profile=profile,
        path_or_url=url,
        method=method,
        headers=arguments.get("headers") if isinstance(arguments.get("headers"), dict) else None,
        json_body=arguments.get("json_body"),
        body=arguments.get("body"),
        timeout_s=int(arguments.get("timeout_s") or 30),
    )
