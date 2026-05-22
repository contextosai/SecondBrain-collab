"""Diagnostics for local-agent hardware fit and execution isolation posture."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from brain.providers.model_profiles import (
    ModelProfileDecision,
    ModelProfileRequirement,
    configured_model_profiles,
    rank_model_profiles,
)
from brain.runtime.hardware import HardwareSnapshot, detect_hardware_snapshot
from brain.sandbox.policy import CommandPreflight, ExecutionIsolationPolicy
from brain.sandbox.policy import shell_exec_policy_from_settings

DiagnosticStatus = Literal["healthy", "degraded", "unhealthy", "disabled"]

_READ_ONLY_PROBE = "python3 -c \"print('ok')\""
_WRITE_LIKE_PROBE = (
    "python3 -c \"from pathlib import Path; Path('sb_policy_probe.txt').write_text('ok')\""
)


def local_agent_stack_payload(
    settings: Any,
    *,
    min_context_tokens: int = 0,
    requires_tools: bool = False,
    allow_cpu: bool = True,
) -> dict[str, Any]:
    """Return a deterministic local-agent stack readiness payload."""

    hardware = detect_hardware_snapshot()
    preferred_profile = getattr(
        getattr(settings, "model_routing", None), "preferred_local_profile", None
    )
    requirement = ModelProfileRequirement(
        require_local=True,
        min_context_tokens=max(0, int(min_context_tokens)),
        requires_tools=bool(requires_tools),
        allow_cpu=bool(allow_cpu),
        preferred_profile_id=preferred_profile,
    )
    profiles = configured_model_profiles(settings)
    decisions = rank_model_profiles(
        profiles=profiles,
        hardware=hardware,
        requirement=requirement,
    )
    best = _best_available_local(decisions)
    profile_score = best.score if best is not None else 0

    shell_policy = shell_exec_policy_from_settings(getattr(settings, "shell_exec"))
    preflights = _preflight_samples(shell_policy)
    isolation = _execution_isolation_payload(settings, shell_policy, preflights)
    overall_score = round((profile_score + int(isolation["score"])) / 2)
    recommendations = [
        *_profile_recommendations(best),
        *_isolation_recommendations(isolation),
    ]

    return {
        "status": _status_from_score(overall_score),
        "score": overall_score,
        "hardware": _hardware_payload(hardware),
        "model_profiles": {
            "score": profile_score,
            "requirement": {
                "require_local": requirement.require_local,
                "min_context_tokens": requirement.min_context_tokens,
                "requires_tools": requirement.requires_tools,
                "prefer_native_tool_calling": requirement.prefer_native_tool_calling,
                "allow_cpu": requirement.allow_cpu,
                "preferred_profile_id": requirement.preferred_profile_id,
            },
            "best": best.to_dict() if best is not None else None,
            "decisions": [decision.to_dict() for decision in decisions],
        },
        "execution_isolation": isolation,
        "recommendations": recommendations,
    }


def _hardware_payload(hardware: HardwareSnapshot) -> dict[str, Any]:
    payload = hardware.to_dict()
    payload["effective_vram_bytes"] = hardware.effective_vram_bytes()
    payload["has_cuda"] = hardware.has_cuda
    payload["has_mps"] = hardware.has_mps
    return payload


def _best_available_local(
    decisions: list[ModelProfileDecision],
) -> ModelProfileDecision | None:
    for decision in decisions:
        if decision.available and decision.profile.is_local:
            return decision
    return None


def _preflight_samples(
    policy: ExecutionIsolationPolicy,
) -> dict[str, CommandPreflight]:
    cwd = policy.allowed_cwd or Path.cwd()
    return {
        "read_only": policy.command_preflight(_READ_ONLY_PROBE, cwd=cwd),
        "write_like": policy.command_preflight(_WRITE_LIKE_PROBE, cwd=cwd),
    }


def _execution_isolation_payload(
    settings: Any,
    policy: ExecutionIsolationPolicy,
    preflights: dict[str, CommandPreflight],
) -> dict[str, Any]:
    shell_exec = getattr(settings, "shell_exec")
    sandbox = getattr(settings, "sandbox")
    checks = _isolation_checks(settings, policy, preflights)
    score = round(sum(int(check["score"]) for check in checks) / len(checks)) if checks else 0
    return {
        "status": _status_from_score(score),
        "score": score,
        "shell_exec": {
            "enabled": bool(getattr(shell_exec, "enabled", False)),
            "backend": policy.backend,
            "network_mode": policy.network_mode,
            "require_hard_sandbox_for_writes": bool(
                getattr(shell_exec, "require_hard_sandbox_for_writes", True)
            ),
            "allow_unsafe_local": bool(getattr(shell_exec, "allow_unsafe_local", False)),
            "cwd_root": str(getattr(shell_exec, "cwd_root")),
            "writable_roots": [str(path) for path in getattr(shell_exec, "writable_roots", [])],
            "allowlist": list(getattr(shell_exec, "allowlist", []) or []),
            "denylist": list(getattr(shell_exec, "denylist", []) or []),
            "timeout_s": int(getattr(shell_exec, "timeout_s", 30)),
        },
        "sandbox": {
            "backend": str(getattr(sandbox, "backend", "local")),
            "fail_if_unavailable": bool(getattr(sandbox, "fail_if_unavailable", False)),
            "image": str(getattr(sandbox, "image", "")),
            "mem_limit": str(getattr(sandbox, "mem_limit", "")),
            "timeout_s": int(getattr(sandbox, "timeout_s", 30)),
        },
        "preflight_samples": {name: preflight.to_dict() for name, preflight in preflights.items()},
        "checks": checks,
    }


def _isolation_checks(
    settings: Any,
    policy: ExecutionIsolationPolicy,
    preflights: dict[str, CommandPreflight],
) -> list[dict[str, Any]]:
    shell_exec = getattr(settings, "shell_exec")
    sandbox = getattr(settings, "sandbox")
    checks: list[dict[str, Any]] = []

    shell_enabled = bool(getattr(shell_exec, "enabled", False))
    checks.append(
        _check(
            "shell_exec_enabled",
            "healthy" if shell_enabled else "disabled",
            100 if shell_enabled else 75,
            "shell_exec is enabled" if shell_enabled else "shell_exec is disabled",
        )
    )

    allow_unsafe_local = bool(getattr(shell_exec, "allow_unsafe_local", False))
    require_hard = bool(getattr(shell_exec, "require_hard_sandbox_for_writes", True))
    if allow_unsafe_local:
        hard_write_status: DiagnosticStatus = "unhealthy"
        hard_write_score = 20
        hard_write_message = "write-like commands may run on the host local executor"
    elif require_hard and policy.hard_isolation:
        hard_write_status = "healthy"
        hard_write_score = 100
        hard_write_message = "write-like commands require hard isolation"
    elif require_hard:
        hard_write_status = "degraded"
        hard_write_score = 80
        hard_write_message = "write-like commands fail closed until docker/e2b is configured"
    else:
        hard_write_status = "degraded"
        hard_write_score = 45
        hard_write_message = "hard isolation is not required for write-like commands"
    checks.append(
        _check("hard_write_isolation", hard_write_status, hard_write_score, hard_write_message)
    )

    sandbox_backend = str(getattr(sandbox, "backend", "local"))
    fail_if_unavailable = bool(getattr(sandbox, "fail_if_unavailable", False))
    if sandbox_backend in {"docker", "e2b"} and fail_if_unavailable:
        sandbox_status: DiagnosticStatus = "healthy"
        sandbox_score = 100
        sandbox_message = "sandbox backend is hard-isolated and fail-closed"
    elif sandbox_backend in {"docker", "e2b"}:
        sandbox_status = "degraded"
        sandbox_score = 70
        sandbox_message = "sandbox backend can fall back when unavailable"
    else:
        sandbox_status = "unhealthy" if allow_unsafe_local else "degraded"
        sandbox_score = 35 if allow_unsafe_local else 60
        sandbox_message = "sandbox backend is local"
    checks.append(_check("sandbox_backend", sandbox_status, sandbox_score, sandbox_message))

    network_mode = policy.network_mode
    if network_mode == "none":
        network_status: DiagnosticStatus = "healthy"
        network_score = 100
        network_message = "shell_exec network access is denied by default"
    elif network_mode == "restricted":
        network_status = "degraded"
        network_score = 80
        network_message = "shell_exec network access is restricted"
    else:
        network_status = "degraded"
        network_score = 65
        network_message = "shell_exec network access is enabled"
    checks.append(_check("network_mode", network_status, network_score, network_message))

    write_preflight = preflights["write_like"]
    if write_preflight.allowed and policy.hard_isolation:
        preflight_status: DiagnosticStatus = "healthy"
        preflight_score = 100
    elif write_preflight.allowed:
        preflight_status = "unhealthy" if allow_unsafe_local else "degraded"
        preflight_score = 25 if allow_unsafe_local else 65
    elif require_hard and policy.backend == "local":
        preflight_status = "degraded"
        preflight_score = 80
    else:
        preflight_status = "degraded"
        preflight_score = 60
    checks.append(
        _check(
            "write_preflight",
            preflight_status,
            preflight_score,
            write_preflight.reason,
        )
    )
    return checks


def _check(
    code: str,
    status: DiagnosticStatus,
    score: int,
    message: str,
) -> dict[str, Any]:
    return {
        "code": code,
        "status": status,
        "score": max(0, min(100, int(score))),
        "message": message,
    }


def _profile_recommendations(best: ModelProfileDecision | None) -> list[str]:
    if best is None:
        return ["Configure or install a local model profile that satisfies the task envelope."]
    if best.status == "degraded":
        return [
            f"Best local profile {best.profile.profile_id} is degraded; review RAM/VRAM/context warnings."
        ]
    return []


def _isolation_recommendations(isolation: dict[str, Any]) -> list[str]:
    recommendations: list[str] = []
    shell_exec = isolation["shell_exec"]
    sandbox = isolation["sandbox"]
    if shell_exec["allow_unsafe_local"]:
        recommendations.append("Disable shell_exec.allow_unsafe_local for agent-facing runtimes.")
    if shell_exec["backend"] == "local" and shell_exec["require_hard_sandbox_for_writes"]:
        recommendations.append(
            "Set shell_exec.isolation_backend to docker once Docker is available for write-like commands."
        )
    if shell_exec["network_mode"] == "on":
        recommendations.append("Set shell_exec.network_mode to none for private local-agent tasks.")
    if sandbox["backend"] == "local":
        recommendations.append("Use sandbox.backend docker or e2b for generated-code execution.")
    if not sandbox["fail_if_unavailable"]:
        recommendations.append("Set sandbox.fail_if_unavailable true to avoid unsafe fallback.")
    return recommendations


def _status_from_score(score: int) -> DiagnosticStatus:
    if score >= 90:
        return "healthy"
    if score >= 60:
        return "degraded"
    return "unhealthy"


__all__ = ["local_agent_stack_payload"]
